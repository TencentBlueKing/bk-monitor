import logging
from collections import defaultdict
from typing import Any

from bkm_ipchooser import config, constants, types
from bkm_ipchooser.api import BkApi
from bkm_ipchooser.handlers.base import BaseHandler
from bkm_ipchooser.handlers.topo_handler import TopoHandler
from bkm_ipchooser.tools import batch_request, topo_tool
from bkm_ipchooser.tools.gse_tool import fill_agent_status, fill_agent_status_batched

logger = logging.getLogger("bkm_ipchooser")


class Template:
    def __init__(self, scope_list: types.ScopeList, template_type: str, template_id: int = None):
        self.scope_list = scope_list
        self.template_type = template_type
        self.template_id = template_id
        # 暂时不支持多业务同时查询
        self.bk_biz_id = [scope["bk_biz_id"] for scope in self.scope_list][0]
        self.meta = BaseHandler.get_meta_data(self.bk_biz_id)

    def list_templates(self, template_id_list: list[int] = None) -> list[types.Template]:
        templates = self.query_cc_templates(template_id_list)
        return self.format_templates(templates)

    def format_templates(self, templates: list[dict]) -> list[types.Template]:
        """格式化CC API接口获取到的模板列表"""
        raise NotImplementedError

    def query_template_nodes(self, start: int, page_size: int):
        """分页查询模板下的节点列表"""
        raise NotImplementedError

    def query_template_hosts(self, start: int, page_size: int):
        raise NotImplementedError

    def fill_host_count(self, templates: list[types.Template]):
        """填充模板下主机数量"""
        params_list = [
            {
                "template_id": template["id"],
                "fields": constants.CommonEnum.FETCH_HOST_COUNT_FIELDS.value,
            }
            for template in templates
        ]
        template_host_result = batch_request.request_multi_thread(
            func=self.fetch_template_host_total, params_list=params_list, get_data=lambda x: x
        )
        template_host_map = {i["id"]: len(i["data"]) for i in template_host_result}
        for template in templates:
            template["count"] = template_host_map.get(template["id"], 0)

    def list_template_nodes(self, start: int, page_size: int) -> dict[str, Any]:
        """获取节点列表"""
        result = {"start": 0, "page_size": 500, "total": 0, "data": []}
        nodes = self.query_template_nodes(start=start, page_size=page_size)
        if not nodes or not nodes["info"]:
            return result
        result["total"] = nodes["count"]
        nodes = nodes["info"]
        nodes = [self.format_template_node(node) for node in nodes]
        self.fill_node_path(nodes)
        result["data"] = nodes
        return result

    def agent_statistics(self, template_id_list: list[int], only_host_count: bool = False) -> list[dict]:
        """统计模板下主机的agent状态"""
        templates = self.list_templates(template_id_list=template_id_list)
        if not templates:
            return []

        # 模板较多时走「业务拓扑归组」路径，避免逐模板探测/分页/查状态造成扇出放大
        if self.should_use_topology(len(templates)):
            topology_result = self.topology_agent_statistics(templates, only_host_count=only_host_count)
            if topology_result is not None:
                return topology_result

        params_list = [{"template": template, "only_host_count": only_host_count} for template in templates]
        template_agent_result = batch_request.request_multi_thread(
            self.template_agent_statistics, params_list=params_list, get_data=lambda x: x
        )
        return template_agent_result

    def should_use_topology(self, template_count: int) -> bool:
        """模板数超过阈值时走拓扑归组路径，否则保留逐模板链路（小请求不倒退）"""
        return template_count > config.IP_CHOOSER_TOPOLOGY_STAT_THRESHOLD

    def get_topology_dimension_map(self) -> dict[int, int]:
        """子类实现：返回「拓扑维度ID -> 模板ID」映射（维度为模块或集群）"""
        raise NotImplementedError

    def get_topology_dimension_field(self) -> str:
        """子类实现：拓扑关系记录中用于归属模板的字段名"""
        raise NotImplementedError

    @property
    def template_result_key(self) -> str:
        """子类实现：返回结果中模板标识字段名（如 service_template / set_template）"""
        raise NotImplementedError

    def build_topology_template_host_map(
        self, relations: list[dict], dimension_map: dict[int, int] | None = None
    ) -> dict[int, list[int]]:
        """按拓扑关系归组模板的主机列表（主机去重、忽略未归属任何模板的默认节点）"""
        dimension_map = dimension_map if dimension_map is not None else self.get_topology_dimension_map()
        dimension_field = self.get_topology_dimension_field()
        grouped: dict[int, set] = defaultdict(set)
        for relation in relations:
            template_id = dimension_map.get(relation.get(dimension_field), 0)
            if not template_id:
                continue
            host_id = relation.get("bk_host_id")
            if host_id is None:
                continue
            grouped[template_id].add(host_id)
        return {template_id: sorted(hosts) for template_id, hosts in grouped.items()}

    def count_topology_template_nodes(self, dimension_map: dict[int, int] | None = None) -> dict[int, int]:
        """按拓扑维度表统计每个模板下的节点数"""
        dimension_map = dimension_map if dimension_map is not None else self.get_topology_dimension_map()
        counts: dict[int, int] = defaultdict(int)
        for template_id in dimension_map.values():
            if template_id:
                counts[template_id] += 1
        return counts

    def fetch_current_host_topo_relations(self) -> list[dict]:
        """按页拉取业务当前的主机-拓扑关系。

        不复用拓扑树的 5 分钟缓存：统计需反映 CMDB 当前归属，避免主机迁移后统计与详情
        不一致。每页条数由 IP_CHOOSER_TOPOLOGY_RELATION_PAGE_SIZE 控制。
        """
        return batch_request.batch_request(
            func=BkApi.find_host_topo_relation,
            params={"bk_biz_id": self.bk_biz_id, "no_request": True},
            get_data=lambda x: x["data"],
            limit=config.IP_CHOOSER_TOPOLOGY_RELATION_PAGE_SIZE,
        )

    def topology_agent_statistics(self, templates: list[dict], only_host_count: bool = False) -> list[dict] | None:
        """基于业务拓扑归组的统计：一次拉全量关系，按模板归组并去重后批量查状态。

        拓扑关系或维度表缺失/异常时返回 None，由调用方回退到逐模板链路。
        """
        try:
            relations = self.fetch_current_host_topo_relations()
            if not relations:
                return None

            dimension_map = self.get_topology_dimension_map()
            if not dimension_map:
                logger.warning("拓扑归组跳过：业务 %s 维度表为空，回退逐模板", self.bk_biz_id)
                return None
        except Exception as e:
            logger.warning("拓扑归组准备失败，回退逐模板: bk_biz_id=%s, err=%s", self.bk_biz_id, e)
            return None

        template_host_map = self.build_topology_template_host_map(relations, dimension_map)
        # 只保留本次请求的模板：子集请求不应连带查询其余模板的主机状态
        requested_template_ids = {template["id"] for template in templates}
        template_host_map = {
            template_id: hosts
            for template_id, hosts in template_host_map.items()
            if template_id in requested_template_ids
        }
        node_counts = {} if only_host_count else self.count_topology_template_nodes(dimension_map)

        statuses: dict[int, int] = {}
        if not only_host_count:
            statuses = fill_agent_status_batched(template_host_map, self.bk_biz_id)

        results: list[dict] = []
        for template in templates:
            template_id = template["id"]
            hosts = template_host_map.get(template_id, [])
            result: dict[str, Any] = {
                self.template_result_key: {"id": template_id, "name": template["name"], "meta": self.meta},
                "host_count": len(hosts),
            }
            if only_host_count:
                results.append(result)
                continue

            host_list = []
            for host_id in hosts:
                host_item = {"bk_host_id": host_id}
                if host_id in statuses:
                    host_item["status"] = statuses[host_id]
                host_list.append(host_item)
            result.update(TopoHandler.count_agent_status(host_list))
            result["node_count"] = node_counts.get(template_id, 0)
            results.append(result)
        return results

    def template_agent_statistics(self, template: dict, only_host_count: bool = False) -> list[dict]:
        """统计模板下主机的agent状态"""
        raise NotImplementedError

    def service_instance_counts(self, template_id_list: list[int]) -> list[dict]:
        """统计模板下服务实例数量"""
        raise NotImplementedError

    def service_instance_count(self, template: dict) -> dict:
        """统计模板下服务实例数量"""
        raise NotImplementedError

    def list_template_hosts(self, start: int, page_size: int) -> dict[str, Any]:
        """获取主机列表, 带分页"""
        result = {"start": start, "page_size": page_size, "count": 0, "data": []}
        hosts = self.query_template_hosts(start=start, page_size=page_size)
        if not hosts or not hosts["info"]:
            return result
        result["count"] = hosts["count"]
        hosts = hosts["info"]
        fill_agent_status(hosts, self.bk_biz_id)
        result["data"] = BaseHandler.format_hosts(hosts, self.bk_biz_id)

        return result

    def query_cc_templates(self, template_id_list: list[int] = None) -> list[dict]:
        """子类实现查询CC API接口获取模板列表"""
        raise NotImplementedError

    def fetch_template_node_total(self, template_id: int) -> dict:
        """
        子类实现获取模板下所有节点
        param: template_id: 模板ID
        param: fields: 需要返回的字段, 默认返回所有字段, 当只为了统计总数的时候, 可以只返回bk_set_id
        """
        raise NotImplementedError

    def fetch_template_host_total(
        self, template_id: int, fields: list[str] = constants.CommonEnum.SIMPLE_HOST_FIELDS.value
    ) -> dict:
        """
        子类实现获取模板下所有主机
        param: template_id: 模板ID
        param: fields: 需要返回的字段, 默认返回所有字段, 当只为了统计总数的时候, 可以只返回bk_host_id
        """
        raise NotImplementedError

    def format_template_node(self, node: dict) -> types.TemplateNode:
        """子类实现模板节点格式化"""
        raise NotImplementedError

    def fill_node_path(self, node_list: list[dict]):
        """获取节点路径"""
        result = []
        if not node_list:
            return result

        def _build_node_key(object_id, instance_id) -> str:
            return f"{object_id}-{instance_id}"

        params = {
            "bk_biz_id": self.bk_biz_id,
            "bk_nodes": [
                {
                    "bk_obj_id": node["object_id"],
                    "bk_inst_id": node["instance_id"],
                }
                for node in node_list
            ],
        }
        topo_node_paths = BkApi.find_topo_node_paths(params)
        if not topo_node_paths:
            return result

        node_path_map = {}
        for topo_node_path in topo_node_paths:
            node_key = _build_node_key(topo_node_path["bk_obj_id"], topo_node_path["bk_inst_id"])
            node_path = [topo_tool.TopoTool.format_topo_node(bk_path) for bk_path in topo_node_path["bk_paths"][0]]
            node_path.append(topo_tool.TopoTool.format_topo_node(topo_node_path))
            node_path_map[node_key] = node_path

        for node in node_list:
            node_key = _build_node_key(node["object_id"], node["instance_id"])
            node["node_path"] = node_path_map[node_key]
            if node["node_path"]:
                node["node_path"][-1]["count"] = node["count"]

        return result


class SetTemplate(Template):
    """集群模板"""

    def __init__(self, scope_list: types.ScopeList, template_id: int = None):
        super().__init__(
            scope_list=scope_list, template_id=template_id, template_type=constants.TemplateType.SET_TEMPLATE.value
        )

    def query_cc_templates(self, template_id_list: list[int] = None):
        """调用CC接口获取集群模板"""
        params = {"bk_biz_id": self.bk_biz_id}
        if template_id_list:
            params["set_template_ids"] = template_id_list
        return BkApi.list_set_template(params)

    def format_templates(self, templates: list[dict]) -> list[types.Template]:
        """格式化CC API接口获取到的模板列表"""
        BaseHandler.sort_by_name(templates)
        return [
            {
                "id": template.get("id"),
                "name": template.get("name"),
                "template_type": self.template_type,
                "last_time": template.get("last_time"),
                "meta": self.meta,
            }
            for template in templates
        ]

    def query_template_nodes(self, start: int, page_size: int) -> list[types.TemplateNode]:
        params = {
            "bk_biz_id": self.bk_biz_id,
            "fields": constants.CommonEnum.DEFAULT_SET_FIELDS.value,
            "page": {
                "start": start,
                "limit": page_size,
            },
            "condition": {
                "set_template_id": self.template_id,
            },
        }
        result = BkApi.search_set(params)

        # 查询服务实例数量
        service_instances = batch_request.batch_request(
            func=BkApi.list_service_instance_by_set_template,
            params={"bk_biz_id": self.bk_biz_id, "set_template_id": self.template_id},
        )
        modules = batch_request.batch_request(
            func=BkApi.search_module,
            params={"bk_biz_id": self.bk_biz_id, "condition": {"set_template_id": self.template_id}},
        )
        module_to_set = {module["bk_module_id"]: module["bk_set_id"] for module in modules}
        set_to_service_instance_count = defaultdict(int)
        for service_instance in service_instances:
            if service_instance["bk_module_id"] not in module_to_set:
                continue
            set_to_service_instance_count[module_to_set[service_instance["bk_module_id"]]] += 1
        for node in result["info"]:
            node["count"] = set_to_service_instance_count[node["bk_set_id"]]

        return result

    def query_template_hosts(self, start: int, page_size: int) -> list[types.FormatHostInfo]:
        params = {
            "bk_biz_id": self.bk_biz_id,
            "bk_set_template_ids": [self.template_id],
            "fields": constants.CommonEnum.DEFAULT_HOST_FIELDS.value,
            "page": {
                "start": start,
                "limit": page_size,
            },
        }
        return BkApi.find_host_by_set_template(params)

    def fetch_template_host_total(
        self, template_id: int, fields: list[str] = constants.CommonEnum.SIMPLE_HOST_FIELDS.value
    ) -> dict:
        result = {
            "id": template_id,
            "data": [],
        }
        params = {
            "bk_biz_id": self.bk_biz_id,
            "bk_set_template_ids": [template_id],
            "fields": fields,
            # 此处添加no_request参数，避免多线程调用时, 用户信息被覆盖
            "no_request": True,
        }
        host_list = batch_request.batch_request(func=BkApi.find_host_by_set_template, params=params)
        if not host_list:
            return result
        result["data"] = host_list
        return result

    def template_agent_statistics(self, template: dict, only_host_count: bool = False) -> dict[str, Any]:
        """统计模板下主机的agent状态"""
        result = {"set_template": {"id": template["id"], "name": template["name"], "meta": self.meta}}

        host_list = self.fetch_template_host_total(
            template["id"], fields=constants.CommonEnum.SIMPLE_HOST_FIELDS.value
        )["data"]
        result["host_count"] = len(host_list)

        if only_host_count:
            return result

        TopoHandler.fill_agent_status(host_list, self.bk_biz_id)
        result.update(TopoHandler.count_agent_status(host_list))
        result["node_count"] = len(self.fetch_template_node_total(template["id"])["data"])

        return result

    def get_topology_dimension_map(self) -> dict[int, int]:
        """集群模板按 set_template_id 归属集群：返回 {bk_set_id: set_template_id}"""
        sets = batch_request.batch_request(
            func=BkApi.search_set,
            params={
                "bk_biz_id": self.bk_biz_id,
                "fields": ["bk_set_id", "set_template_id"],
                "no_request": True,
            },
        )
        return {s["bk_set_id"]: s.get("set_template_id") or 0 for s in sets or [] if s.get("set_template_id")}

    def get_topology_dimension_field(self) -> str:
        return "bk_set_id"

    @property
    def template_result_key(self) -> str:
        return "set_template"

    def service_instance_counts(self, template_id_list: list[int]) -> list[dict]:
        """统计模板下服务实例数量"""
        templates = self.list_templates(template_id_list=template_id_list)
        params_list = [{"template": template} for template in templates]
        template_service_instance_result = batch_request.request_multi_thread(
            self.service_instance_count, params_list=params_list, get_data=lambda x: x
        )
        return template_service_instance_result

    def service_instance_count(self, template: dict) -> dict:
        # 统计模板下服务实例数量
        result = {"set_template": {"id": template["id"], "name": template["name"], "meta": self.meta}}
        service_instance_result = BkApi.list_service_instance_by_set_template(
            {"bk_biz_id": self.bk_biz_id, "set_template_id": template["id"], "page": {"start": 0, "limit": 1}}
        )
        result["count"] = service_instance_result["count"]

        # 统计模板下的节点数量
        sets_result = BkApi.search_set(
            {
                "bk_biz_id": self.bk_biz_id,
                "fields": constants.CommonEnum.DEFAULT_SET_FIELDS.value,
                "no_request": True,
                "condition": {"set_template_id": template["id"]},
                "page": {"start": 0, "limit": 1},
            }
        )
        result["node_count"] = sets_result["count"]

        return result

    def fetch_template_node_total(self, template_id: int) -> dict:
        """
        获取模板下所有节点
        param: template_id: 模板ID
        param: fields: 需要返回的字段, 默认返回所有字段, 当只为了统计总数的时候, 可以只返回bk_set_id
        """
        result = {"template_id": template_id, "data": []}
        params = {
            "bk_biz_id": self.bk_biz_id,
            "fields": constants.CommonEnum.DEFAULT_SET_FIELDS.value,
            "condition": {"set_template_id": template_id},
            "no_request": True,
        }
        node_list = batch_request.batch_request(func=BkApi.search_set, params=params)
        if not node_list:
            return result
        result["data"] = node_list
        return result

    def format_template_node(self, node: dict) -> types.TemplateNode:
        """格式化节点"""
        return dict(
            instance_id=node.get("bk_set_id"),
            instance_name=node.get("bk_set_name"),
            template_id=node.get("set_template_id"),
            object_id=constants.ObjectType.SET.value,
            object_name=constants.ObjectType.get_member_value__alias_map().get(constants.ObjectType.SET.value),
            meta=self.meta,
            count=node.get("count", 0),
        )


class ServiceTemplate(Template):
    """服务模板"""

    def __init__(self, scope_list: types.ScopeList, template_id: int = None):
        super().__init__(
            scope_list=scope_list, template_id=template_id, template_type=constants.TemplateType.SERVICE_TEMPLATE.value
        )

    def query_cc_templates(self, template_id_list: list[int] = None):
        """调用CC接口获取服务模板"""
        params = {"bk_biz_id": self.bk_biz_id}
        if template_id_list:
            params["service_template_ids"] = template_id_list
        return BkApi.list_service_template(params)

    def format_templates(self, templates: list[dict]) -> list[types.Template]:
        """格式化CC API接口获取到的模板列表"""
        service_category_list = BkApi.list_service_category({"bk_biz_id": self.bk_biz_id})
        service_category_map = {}
        if service_category_list and service_category_list["info"]:
            for category in service_category_list["info"]:
                service_category_map[category["id"]] = category["name"]

        BaseHandler.sort_by_name(templates)
        return [
            {
                "id": template.get("id"),
                "name": template.get("name"),
                "template_type": self.template_type,
                "last_time": template.get("last_time"),
                "meta": self.meta,
                "service_category": service_category_map.get(template.get("service_category_id"), ""),
            }
            for template in templates
        ]

    def query_template_nodes(self, start: int, page_size: int) -> list[types.TemplateNode]:
        params = {
            "bk_biz_id": self.bk_biz_id,
            "fields": constants.CommonEnum.DEFAULT_MODULE_FIELDS.value,
            "page": {
                "start": start,
                "limit": page_size,
            },
            "condition": {
                "service_template_id": self.template_id,
            },
        }
        result = BkApi.search_module(params)

        # 查询服务实例数量
        service_instances = batch_request.batch_request(
            func=BkApi.list_service_instance_detail, params={"bk_biz_id": self.bk_biz_id}, limit=200
        )
        instance_counts = defaultdict(int)
        for service_instance in service_instances:
            if service_instance["service_template_id"] != self.template_id:
                continue
            instance_counts[service_instance["bk_module_id"]] += 1

        for node in result["info"]:
            node["count"] = instance_counts[node["bk_module_id"]]
        return result

    def query_template_hosts(self, start: int, page_size: int) -> list[types.FormatHostInfo]:
        params = {
            "bk_biz_id": self.bk_biz_id,
            "bk_service_template_ids": [self.template_id],
            "fields": constants.CommonEnum.DEFAULT_HOST_FIELDS.value,
            "page": {
                "start": start,
                "limit": page_size,
            },
        }
        return BkApi.find_host_by_service_template(params)

    def template_agent_statistics(self, template: dict, only_host_count: bool = False) -> dict[str, Any]:
        """统计模板下主机的agent状态"""
        result = {"service_template": {"id": template["id"], "name": template["name"], "meta": self.meta}}

        host_list = self.fetch_template_host_total(
            template["id"], fields=constants.CommonEnum.SIMPLE_HOST_FIELDS.value
        )["data"]
        result["host_count"] = len(host_list)

        if only_host_count:
            return result

        TopoHandler.fill_agent_status(host_list, self.bk_biz_id)
        result.update(TopoHandler.count_agent_status(host_list))
        result["node_count"] = len(self.fetch_template_node_total(template["id"])["data"])

        return result

    def service_instance_counts(self, template_id_list: list[int]) -> list[dict]:
        """统计模板下服务实例数量"""
        templates = self.list_templates(template_id_list=template_id_list)

        # 查询服务实例
        service_instances = batch_request.batch_request(
            func=BkApi.list_service_instance_detail, params={"bk_biz_id": self.bk_biz_id}, limit=200
        )
        template_counts = defaultdict(lambda: 0)
        for service_instance in service_instances:
            template_counts[service_instance["service_template_id"]] += 1

        # 查询节点
        module_result = batch_request.request_multi_thread(
            func=BkApi.search_module,
            params_list=[
                {
                    "params": {
                        "bk_biz_id": self.bk_biz_id,
                        "condition": {"service_template_id": template_id},
                        "page": {"limit": 1, "start": 0},
                    }
                }
                for template_id in template_id_list
            ],
            get_data=lambda x: (x["info"][0]["service_template_id"], x["count"]) if x["count"] else (0, 0),
        )
        template_node_counts = defaultdict(int)
        for template_id, count in module_result:
            template_node_counts[template_id] = count

        result = []
        for template in templates:
            result.append(
                {
                    "service_template": {
                        "id": template["id"],
                        "name": template["name"],
                        "meta": self.meta,
                    },
                    "count": template_counts[template["id"]],
                    "node_count": template_node_counts[template["id"]],
                }
            )
        return result

    def fetch_template_node_total(self, template_id: int) -> dict:
        """
        获取模板下所有节点
        param: template_id: 模板ID
        param: fields: 需要返回的字段, 默认返回所有字段, 当只为了统计总数的时候, 可以只返回bk_module_id
        """
        result = {"template_id": template_id, "data": []}
        params = {
            "bk_biz_id": self.bk_biz_id,
            "fields": constants.CommonEnum.DEFAULT_MODULE_FIELDS.value,
            "no_request": True,
        }
        node_list = batch_request.batch_request(func=BkApi.search_module, params=params)
        if not node_list:
            return result

        node_list = [node for node in node_list if node.get("service_template_id") == template_id]
        result["data"] = node_list
        return result

    def get_topology_dimension_map(self) -> dict[int, int]:
        """服务模板按 service_template_id 归属模块：返回 {bk_module_id: service_template_id}"""
        modules = batch_request.batch_request(
            func=BkApi.search_module,
            params={
                "bk_biz_id": self.bk_biz_id,
                "fields": ["bk_module_id", "service_template_id"],
                "no_request": True,
            },
        )
        return {
            m["bk_module_id"]: m.get("service_template_id") or 0 for m in modules or [] if m.get("service_template_id")
        }

    def get_topology_dimension_field(self) -> str:
        return "bk_module_id"

    @property
    def template_result_key(self) -> str:
        return "service_template"

    def fetch_template_host_total(
        self, template_id: int, fields: list[str] = constants.CommonEnum.SIMPLE_HOST_FIELDS.value
    ) -> dict:
        result = {
            "id": template_id,
            "data": [],
        }
        params = {
            "bk_biz_id": self.bk_biz_id,
            "bk_service_template_ids": [template_id],
            "fields": fields,
            # 此处添加no_request参数，避免多线程调用时, 用户信息被覆盖
            "no_request": True,
        }
        host_list = batch_request.batch_request(func=BkApi.find_host_by_service_template, params=params)
        if not host_list:
            return result
        result["data"] = host_list
        return result

    def format_template_node(self, node: dict) -> types.TemplateNode:
        """格式化节点"""
        return dict(
            instance_id=node.get("bk_module_id"),
            instance_name=node.get("bk_module_name"),
            template_id=node.get("service_template_id"),
            object_id=constants.ObjectType.MODULE.value,
            object_name=constants.ObjectType.get_member_value__alias_map().get(constants.ObjectType.MODULE.value),
            meta=self.meta,
            count=node.get("count", 0),
        )


class TemplateHandler:
    """模板处理类"""

    def __init__(self, scope_list: types.ScopeList, template_type: str, template_id: int = None):
        self.scope_list = scope_list
        self.template_type = template_type
        self.template_id = template_id

    def get_instance(self) -> ServiceTemplate | SetTemplate:
        """获取模板处理实例"""
        return {
            constants.TemplateType.SET_TEMPLATE.value: SetTemplate,
            constants.TemplateType.SERVICE_TEMPLATE.value: ServiceTemplate,
        }.get(self.template_type)(scope_list=self.scope_list, template_id=self.template_id)

    def list_templates(self, template_id_list: list[int] = None) -> list[types.Template]:
        return self.get_instance().list_templates(template_id_list=template_id_list)

    def list_nodes(self, start: int, page_size: int) -> dict[str, Any]:
        return self.get_instance().list_template_nodes(start=start, page_size=page_size)

    def list_hosts(self, start: int, page_size: int) -> dict[str, Any]:
        return self.get_instance().list_template_hosts(start=start, page_size=page_size)

    def agent_statistics(self, template_id_list: list[int] = None, only_host_count: bool = False) -> list[dict]:
        return self.get_instance().agent_statistics(template_id_list=template_id_list, only_host_count=only_host_count)

    def service_instance_counts(self, template_id_list: list[int] = None) -> list[dict]:
        return self.get_instance().service_instance_counts(template_id_list=template_id_list)
