"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import copy
import json
import re
from collections import defaultdict

import arrow
import pytz
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from apps.api import BkLogApi, TransferApi
from apps.constants import SpacePropertyEnum, UserOperationActionEnum, UserOperationTypeEnum
from apps.decorators import user_operation_record
from apps.exceptions import CreateOrUpdateLogRouterException
from apps.feature_toggle.handlers.toggle import feature_switch
from apps.iam import Permission, ResourceEnum
from apps.log_databus.exceptions import StorageNotExistException
from apps.log_databus.handlers.doris_cluster import DorisClusterHandler
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.models import CollectorConfig
from apps.log_desensitize.constants import (
    MODEL_TO_DICT_EXCLUDE_FIELD,
    DesensitizeRuleStateEnum,
)
from apps.log_desensitize.models import (
    DesensitizeConfig,
    DesensitizeFieldConfig,
    DesensitizeRule,
)
from apps.log_clustering.constants import QUIX_SIGNATURE_FIELD, SIGNATURE_FIELD
from apps.log_clustering.tasks.group import schedule_group_clustering_route_sync
from apps.log_esquery.utils.es_route import EsRoute
from apps.log_search.constants import (
    BKDATA_INDEX_RE,
    COMMON_LOG_INDEX_RE,
    DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME,
    DEFAULT_TIME_FIELD,
    EsHealthStatus,
    GlobalCategoriesEnum,
    IndexSetType,
    InnerTag,
    SearchScopeEnum,
    TimeFieldTypeEnum,
    TimeFieldUnitEnum,
    IndexSetDataType,
    METADATA_ROUTER_SPACE_TYPES,
    PLATFORM_INDEX_OWNER_SPACE_UID_FIELD,
    QUERY_ROUTER_CONFIG_OPTION_NAME,
    ROUTER_SPACE_TYPE_ALL,
    PlatformIndexFilterValueRef,
    PlatformIndexVisibleType,
)
from apps.log_search.exceptions import (
    DesensitizeConfigCreateOrUpdateException,
    DesensitizeConfigDoseNotExistException,
    DesensitizeRuleException,
    IndexCrossClusterException,
    IndexGroupNotExistException,
    IndexListDataException,
    IndexSetDoseNotExistException,
    IndexSetFieldsConfigAlreadyExistException,
    IndexSetFieldsConfigNotExistException,
    IndexSetInnerTagOperatorException,
    IndexSetSourceException,
    IndexSetTagNameExistException,
    IndexSetTagNotExistException,
    IndexTraceNotAcceptException,
    ResultTableIdDuplicateException,
    ScenarioNotSupportedException,
    SearchUnKnowTimeField,
    UnauthorizedResultTableException,
    BaseSearchIndexSetException,
    DataIDNotExistException,
    IndexSetAliasSettingsException,
    ParentIndexSetNotExistException,
    PlatformIndexRouterSyncException,
)
from apps.log_search.handlers.search.config_rule import filter_candidates
from apps.log_search.handlers.search.mapping_handlers import MappingHandlers
from apps.log_search.models import (
    TAG_TYPE_INNER,
    TAG_TYPE_SCENE,
    TAG_TYPE_USER,
    IndexSetCustomConfig,
    IndexSetFieldsConfig,
    IndexSetTag,
    IndexSetUserFavorite,
    LogIndexSet,
    LogIndexSetData,
    Scenario,
    Space,
    StorageClusterRecord,
    UserIndexSetCustomConfig,
    UserIndexSetFieldsConfig,
    UserIndexSetSearchHistory,
)
from apps.log_search.tasks.mapping import sync_single_index_set_mapping_snapshot
from apps.log_search.tasks.sync_index_set_archive import sync_index_set_archive
from apps.log_search.utils import (
    display_index_set_name,
    fetch_request_username,
    get_index_set_data_label,
    get_index_set_rt_id,
)
from apps.log_trace.handlers.proto.proto import Proto
from apps.log_unifyquery.handler.mapping import UnifyQueryMappingHandler
from apps.models import model_to_dict
from apps.utils import APIModel
from apps.utils.bk_data_auth import BkDataAuthHandler
from apps.utils.db import array_hash
from apps.utils.local import (
    get_local_param,
    get_request_app_code,
    get_request_external_username,
    get_request_username,
)
from apps.utils.log import logger
from apps.utils.thread import MultiExecuteFunc
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from bkm_space.utils import space_uid_to_bk_biz_id


class IndexSetHandler(APIModel):
    def __init__(self, index_set_id=None):
        super().__init__()
        self.index_set_id = index_set_id

    @staticmethod
    def get_index_set_for_storage(storage_cluster_id):
        return LogIndexSet.objects.filter(storage_cluster_id=storage_cluster_id)

    def config(self, config_id: int, index_set_ids: list = None, index_set_type: str = IndexSetType.SINGLE.value):
        """修改用户当前索引集的配置"""
        username = get_request_username()
        params = {"username": username, "source_app_code": get_request_app_code(), "defaults": {"config_id": config_id}}
        if index_set_type == IndexSetType.UNION.value:
            index_set_ids_hash = UserIndexSetFieldsConfig.get_index_set_ids_hash(index_set_ids)
            params.update(
                {
                    "index_set_ids": index_set_ids,
                    "index_set_type": IndexSetType.UNION.value,
                    "index_set_ids_hash": index_set_ids_hash,
                }
            )
        else:
            params.update({"index_set_id": self.index_set_id})

        UserIndexSetFieldsConfig.objects.update_or_create(**params)

        if index_set_type == IndexSetType.UNION.value:
            return

        # add user_operation_record
        try:
            log_index_set_obj = LogIndexSet.objects.get(index_set_id=self.index_set_id)
            operation_record = {
                "username": username,
                "biz_id": 0,
                "space_uid": log_index_set_obj.space_uid,
                "record_type": UserOperationTypeEnum.SEARCH,
                "record_sub_type": log_index_set_obj.scenario_id,
                "record_object_id": self.index_set_id,
                "action": UserOperationActionEnum.CONFIG,
                "params": {
                    "index_set_id": self.index_set_id,
                },
            }
        except LogIndexSet.DoesNotExist:
            logger.exception(f"LogIndexSet --> {self.index_set_id} does not exist")
        else:
            user_operation_record.delay(operation_record)

    @classmethod
    def get_all_related_space_uids(cls, space_uid):
        """
        获取当前空间所关联的所有空间ID列表，包括自身
        """
        space_uids = [space_uid]
        space = SpaceApi.get_space_detail(space_uid=space_uid)
        if space and space.space_type_id == SpaceTypeEnum.BKCC.value:
            # 如果查询的是业务空间，则将其关联的其他类型空间的索引集也一并查询出来
            related_space_list = space.extend.get("resources") or []
            space_uids.extend(
                [
                    SpaceApi.gen_space_uid(
                        space_type=relate_space["resource_type"], space_id=relate_space["resource_id"]
                    )
                    for relate_space in related_space_list
                ]
            )
        return space_uids

    @classmethod
    def get_user_index_set(cls, space_uid, is_group=False, scenarios=None):
        space_uids = cls.get_all_related_space_uids(space_uid)
        index_sets = LogIndexSet.get_index_set(scenarios=scenarios, space_uids=space_uids, current_space_uid=space_uid)
        # 补充采集场景
        collector_config_ids = [
            index_set["collector_config_id"] for index_set in index_sets if index_set["collector_config_id"]
        ]
        collector_scenario_map = array_hash(
            data=CollectorConfig.objects.filter(collector_config_id__in=collector_config_ids).values(
                "collector_config_id", "collector_scenario_id"
            ),
            key="collector_config_id",
            value="collector_scenario_id",
        )
        index_set_ids = [index_set["index_set_id"] for index_set in index_sets]
        is_id_to_is_native_doris_map = LogIndexSet.batch_get_is_native_doris(index_set_ids)
        for index_set in index_sets:
            index_set["index_set_name"] = display_index_set_name(
                index_set["index_set_name"], index_set["collector_config_id"]
            )
            index_set["collector_scenario_id"] = collector_scenario_map.get(index_set["collector_config_id"])
            is_support_sql_and_grep = False
            if index_set["support_doris"] and index_set["doris_table_id"]:
                is_support_sql_and_grep = True
            if is_id_to_is_native_doris_map.get(index_set["index_set_id"], False):
                is_support_sql_and_grep = True
            index_set["support_doris"] = is_support_sql_and_grep
        # 不分组，直接返回
        if not is_group:
            return index_sets

        remove_ids = set()
        log_index_sets = []
        other_index_sets = []
        for index_set in index_sets:
            if not index_set["collector_config_id"] and index_set["scenario_id"] == Scenario.LOG:
                log_index_sets.append(index_set)
            else:
                other_index_sets.append(index_set)

        # 先构建一个字典，建立 result_table_id 到 other_index_sets 的映射关系
        rt_id_to_index_mapping = {}
        for index in other_index_sets:
            # 跨空间分发进来的索引集会和本业务的索引集共用同一张 RT，按 RT 猜归属会把两边错误地并成一组
            if index.get(PLATFORM_INDEX_OWNER_SPACE_UID_FIELD) or index.get("is_platform_index"):
                continue
            if index["collector_config_id"] and index["scenario_id"] == Scenario.LOG:
                rt_id = index["indices"][0]["result_table_id"]
                rt_id_to_index_mapping.setdefault(rt_id, []).append(index)

        for log_index_set in log_index_sets:
            if log_index_set.get(PLATFORM_INDEX_OWNER_SPACE_UID_FIELD) or log_index_set.get("is_platform_index"):
                continue
            result_table_id_list = [idx["result_table_id"] for idx in log_index_set["indices"]]
            for rt_id in result_table_id_list:
                if rt_id in rt_id_to_index_mapping:
                    for index in rt_id_to_index_mapping[rt_id]:
                        remove_ids.add(index["index_set_id"])
                        log_index_set.setdefault("children", []).append(index)

        # 处理索引组，数据迁移之后，上面的逻辑可以删除
        index_id_to_index_mapping = {str(index["index_set_id"]): index for index in other_index_sets}
        for log_index_set in log_index_sets:
            if not log_index_set["is_group"]:
                continue
            # 清空indices，用子索引集的indices代替
            child_index_set_ids = [idx["result_table_id"] for idx in log_index_set["indices"]]
            log_index_set["indices"] = []
            log_index_set["children"] = []

            for index_set_id in child_index_set_ids:
                if index_set_id not in index_id_to_index_mapping:
                    continue
                child_index_set = index_id_to_index_mapping[index_set_id]
                # 跨空间分发进来的平台索引集不能被本业务其它索引组按 ID 吃掉
                if child_index_set.get(PLATFORM_INDEX_OWNER_SPACE_UID_FIELD) and not log_index_set.get(
                    PLATFORM_INDEX_OWNER_SPACE_UID_FIELD
                ):
                    continue
                remove_ids.add(child_index_set["index_set_id"])
                log_index_set["children"].append(child_index_set)
                log_index_set["indices"].extend(child_index_set["indices"])

        index_sets = [index_set for index_set in index_sets if index_set["index_set_id"] not in remove_ids]
        return index_sets

    @classmethod
    def post_list(cls, index_sets):
        """
        补充存储集数据分类、数据源、集群名称字段、标签信息、es集群端口号 、es集群域名
        :param index_sets:
        :return:
        """

        # 获取集群列表，集群ID和集群名称的对应关系
        cluster_map = {}

        # 如果有启动日志采集接入，则获取集群列表信息
        if feature_switch("scenario_log") and settings.RUN_VER != "tencent":
            cluster_map = IndexSetHandler.get_cluster_map()
        scenario_choices = dict(Scenario.CHOICES)

        tag_ids_mapping = dict()
        tag_ids_all = set()

        multi_execute_func = MultiExecuteFunc()
        for _index in index_sets:
            # 标签处理
            if _index["tag_ids"]:
                tag_ids_mapping[int(_index["index_set_id"])] = _index["tag_ids"]
                tag_ids_all = tag_ids_all.union(set(_index["tag_ids"]))

            _index["category_name"] = GlobalCategoriesEnum.get_display(_index["category_id"])
            _index["scenario_name"] = scenario_choices.get(_index["scenario_id"])
            _index["storage_cluster_name"] = ",".join(
                {
                    storage_name
                    for storage_name in cluster_map.get(_index["storage_cluster_id"], {})
                    .get("cluster_name", "")
                    .split(",")
                }
            )
            if cluster_map.get(_index["storage_cluster_id"], {}).get("display_name"):
                _index["storage_display_name"] = ",".join(
                    {
                        display_name
                        for display_name in cluster_map.get(_index["storage_cluster_id"], {})
                        .get("display_name", "")
                        .split(",")
                    }
                )

            normal_idx = [idx for idx in _index["indexes"] if idx["apply_status"] == LogIndexSetData.Status.NORMAL]

            if _index["scenario_id"] == Scenario.BKDATA:
                multi_execute_func.append(
                    _index["index_set_id"],
                    BkLogApi.cluster,
                    {
                        "scenario_id": Scenario.BKDATA,
                        "indices": ",".join([index.get("result_table_id") for index in _index.get("indexes", [])]),
                    },
                )

            if len(normal_idx) == len(_index["indexes"]):
                _index["apply_status"] = LogIndexSet.Status.NORMAL
                _index["apply_status_name"] = _("正常")
            else:
                _index["apply_status"] = LogIndexSet.Status.PENDING
                _index["apply_status_name"] = _("审批中")

            # 补充业务ID信息
            _index["bk_biz_id"] = space_uid_to_bk_biz_id(_index["space_uid"])

            if not _index["time_field"]:
                time_field = None
                if _index["indexes"]:
                    time_field = _index["indexes"][0].get("time_field")
                if _index["scenario_id"] in [Scenario.BKDATA, Scenario.LOG] and not time_field:
                    time_field = DEFAULT_TIME_FIELD
                _index["time_field_type"] = TimeFieldTypeEnum.DATE.value
                _index["time_field_unit"] = TimeFieldUnitEnum.MILLISECOND.value
                _index["time_field"] = time_field
        result = multi_execute_func.run()

        # 获取标签信息（排除场景化检索路由标签，仅后端使用，不暴露给前端）
        index_set_tag_objs = IndexSetTag.objects.filter(tag_id__in=tag_ids_all).exclude(tag_type=TAG_TYPE_SCENE)
        index_set_tag_mapping = {
            obj.tag_id: {
                "name": InnerTag.get_choice_label(obj.name),
                "color": obj.color,
                "tag_id": obj.tag_id,
            }
            for obj in index_set_tag_objs
        }

        for _index in index_sets:
            if _index["scenario_id"] == Scenario.BKDATA:
                _index["storage_cluster_id"] = result.get(_index["index_set_id"], {}).get("storage_cluster_id")
                _index["storage_cluster_name"] = ",".join(
                    {
                        storage_name
                        for storage_name in result.get(_index["index_set_id"], {})
                        .get("storage_cluster_name", "")
                        .split(",")
                    }
                )
                # 补充集群的port和domain信息
                _index["storage_cluster_port"] = result.get(_index["index_set_id"], {}).get("storage_cluster_port", "")
                _index["storage_cluster_domain_name"] = result.get(_index["index_set_id"], {}).get(
                    "storage_cluster_domain_name", ""
                )
            else:
                storage_cluster_id = _index["storage_cluster_id"]
                _index["storage_cluster_port"] = cluster_map.get(storage_cluster_id, {}).get("cluster_port", "")
                _index["storage_cluster_domain_name"] = cluster_map.get(storage_cluster_id, {}).get(
                    "cluster_domain_name", ""
                )

            # 补充标签信息
            _index.pop("tag_ids")
            tag_ids = tag_ids_mapping.get(int(_index["index_set_id"]), [])
            if not tag_ids:
                _index["tags"] = list()
                continue

            _index["tags"] = [
                index_set_tag_mapping.get(int(tag_id)) for tag_id in tag_ids if index_set_tag_mapping.get(int(tag_id))
            ]

        return index_sets

    @staticmethod
    def get_cluster_map():
        """
        集群ID和集群名称映射、集群port、集群domain映射关系
        :return:
        """
        cluster_data = TransferApi.get_cluster_info()
        cluster_map = {}
        for cluster_obj in cluster_data:
            cluster_config = cluster_obj["cluster_config"]
            cluster_map.update(
                {
                    cluster_config["cluster_id"]: {
                        "cluster_name": cluster_config.get("cluster_name", ""),
                        "display_name": cluster_config.get("display_name", ""),
                        "cluster_domain_name": cluster_config["domain_name"],
                        "cluster_port": cluster_config["port"],
                    }
                }
            )
        return cluster_map

    @classmethod
    @transaction.atomic()
    def create(
        cls,
        index_set_name,
        space_uid,
        scenario_id,
        view_roles,
        indexes,
        storage_cluster_id=None,
        category_id=None,
        collector_config_id=None,
        is_trace_log=False,
        time_field=None,
        time_field_type=None,
        time_field_unit=None,
        bk_app_code=None,
        username="",
        bcs_project_id="",
        is_editable=True,
        target_fields=None,
        sort_fields=None,
        bcs_cluster_id=None,
        parent_index_set_ids=None,
        parent_index_set_names=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
    ):
        # 创建索引
        index_set_handler = cls.get_index_set_handler(scenario_id)
        view_roles = []
        if not bk_app_code:
            bk_app_code = get_request_app_code()
        index_set = index_set_handler(
            index_set_name,
            space_uid,
            storage_cluster_id,
            view_roles,
            indexes=indexes,
            category_id=category_id,
            collector_config_id=collector_config_id,
            is_trace_log=is_trace_log,
            time_field=time_field,
            time_field_type=time_field_type,
            time_field_unit=time_field_unit,
            bk_app_code=bk_app_code,
            username=username,
            bcs_project_id=bcs_project_id,
            is_editable=is_editable,
            target_fields=target_fields,
            sort_fields=sort_fields,
            bcs_cluster_id=bcs_cluster_id,
            parent_index_set_ids=parent_index_set_ids,
            parent_index_set_names=parent_index_set_names,
            is_platform_index=is_platform_index,
            platform_index_visibility=platform_index_visibility,
            platform_index_filter=platform_index_filter,
        ).create_index_set()

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "biz_id": 0,
            "space_uid": space_uid,
            "record_type": UserOperationTypeEnum.INDEX_SET,
            "record_sub_type": scenario_id,
            "record_object_id": index_set.index_set_id,
            "action": UserOperationActionEnum.CREATE,
            "params": {
                "index_set_name": index_set_name,
                "space_uid": space_uid,
                "storage_cluster_id": storage_cluster_id,
                "scenario_id": scenario_id,
                "view_roles": view_roles,
                "indexes": indexes,
                "category_id": category_id,
                "collector_config_id": collector_config_id,
                "is_trace_log": is_trace_log,
                "time_field": time_field,
                "time_field_type": time_field_type,
                "time_field_unit": time_field_unit,
                "bk_app_code": bk_app_code,
                "target_fields": target_fields,
                "sort_fields": sort_fields,
            },
        }
        # 审计任务投递失败不应回滚已完成提交的索引集更新事务
        try:
            user_operation_record.delay(operation_record)
        except Exception as err:  # pylint: disable=broad-except
            logger.exception(
                "[index_set.%s] enqueue user_operation_record failed, index_set_id=%s, error=%s",
                operation_record.get("action"),
                operation_record.get("record_object_id"),
                err,
            )

        return index_set

    @transaction.atomic()
    def update(
        self,
        index_set_name,
        view_roles,
        indexes,
        category_id=None,
        is_trace_log=False,
        storage_cluster_id=None,
        time_field=None,
        time_field_type=None,
        time_field_unit=None,
        bk_app_code=None,
        username="",
        target_fields=None,
        sort_fields=None,
        bcs_cluster_id=None,
        parent_index_set_ids=None,
        parent_index_set_names=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
        *,
        preserve_active=False,
    ):
        index_set_handler = self.get_index_set_handler(self.scenario_id)
        view_roles = []
        index_set = index_set_handler(
            index_set_name,
            self.data.space_uid,
            storage_cluster_id,
            view_roles,
            indexes=indexes,
            category_id=category_id,
            is_trace_log=is_trace_log,
            time_field=time_field,
            time_field_type=time_field_type,
            time_field_unit=time_field_unit,
            bk_app_code=bk_app_code,
            username=username,
            target_fields=target_fields,
            sort_fields=sort_fields,
            bcs_cluster_id=bcs_cluster_id,
            parent_index_set_ids=parent_index_set_ids,
            parent_index_set_names=parent_index_set_names,
            is_platform_index=is_platform_index,
            platform_index_visibility=platform_index_visibility,
            platform_index_filter=platform_index_filter,
        ).update_index_set(self.data, preserve_active=preserve_active)

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "space_uid": self.data.space_uid,
            "record_type": UserOperationTypeEnum.INDEX_SET,
            "record_sub_type": self.data.scenario_id,
            "record_object_id": self.data.index_set_id,
            "action": UserOperationActionEnum.UPDATE,
            "params": {
                "index_set_name": index_set_name,
                "view_roles": view_roles,
                "indexes": indexes,
                "category_id": category_id,
                "is_trace_log": is_trace_log,
                "storage_cluster_id": storage_cluster_id,
                "time_field": time_field,
                "time_field_type": time_field_type,
                "time_field_unit": time_field_unit,
                "bk_app_code": bk_app_code,
                "target_fields": target_fields,
                "sort_fields": sort_fields,
            },
        }
        # 审计任务投递失败不应回滚已完成提交的索引集更新事务
        try:
            user_operation_record.delay(operation_record)
        except Exception as err:  # pylint: disable=broad-except
            logger.exception(
                "[index_set.%s] enqueue user_operation_record failed, index_set_id=%s, error=%s",
                operation_record.get("action"),
                operation_record.get("record_object_id"),
                err,
            )

        return index_set

    def delete(self, index_set_name=None):
        if index_set_name:
            index_set = LogIndexSet.objects.get(index_set_id=self.index_set_id)
            index_set.index_set_name = index_set_name
            index_set.save()

        index_set_handler = self.get_index_set_handler(self.scenario_id)
        index_set_handler(
            self.data.index_set_name,
            self.data.space_uid,
            self.data.storage_cluster_id,
            self.data.view_roles,
            action="delete",
        ).delete_index_set(self.data)

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "space_uid": self.data.space_uid,
            "record_type": UserOperationTypeEnum.INDEX_SET,
            "record_sub_type": self.data.scenario_id,
            "record_object_id": self.data.index_set_id,
            "action": UserOperationActionEnum.DESTROY,
            "params": "",
        }
        user_operation_record.delay(operation_record)

        return

    def stop(self):
        """
        暂停索引集
        """
        index_set = LogIndexSet.objects.get(index_set_id=self.index_set_id)
        if index_set.is_active:
            index_set.is_active = False
            index_set.save()
            # 暂停不改变普通路由的成员，只需重算父组的聚类覆盖范围。
            schedule_group_clustering_route_sync(index_set.get_parent_index_set_ids())

    def start(self):
        """
        启动索引集
        """
        index_set = LogIndexSet.objects.get(index_set_id=self.index_set_id)
        if not index_set.is_active:
            index_set.is_active = True
            index_set.save()
            BaseIndexSetHandler.schedule_sync_router_by_ids(index_set.get_parent_index_set_ids())

    def add_index(
        self,
        bk_biz_id,
        time_field,
        result_table_id,
        scenario_id,
        storage_cluster_id,
        result_table_name=None,
        time_field_type=None,
        time_field_unit=None,
    ):
        """
        添加索引到索引集内
        """
        # 判断索引集是否已加入此索引
        logger.info(f"[index_set_data][{self.index_set_id}]add_index => {result_table_id}")
        if LogIndexSetData.objects.filter(
            bk_biz_id=bk_biz_id or None, result_table_id=result_table_id, index_set_id=self.index_set_id
        ):
            raise ResultTableIdDuplicateException(
                ResultTableIdDuplicateException.MESSAGE.format(result_table_id=result_table_id)
            )

        # 创建索引集详情
        LogIndexSetDataHandler(
            self.data,
            bk_biz_id,
            time_field,
            result_table_id,
            storage_cluster_id=storage_cluster_id,
            scenario_id=scenario_id,
            time_field_type=time_field_type,
            time_field_unit=time_field_unit,
            result_table_name=result_table_name,
            bk_username=get_request_username(),
        ).add_index()
        return True

    def delete_index(self, bk_biz_id, time_filed, result_table_id):
        """
        删除索引集
        """
        LogIndexSetDataHandler(
            self.data, bk_biz_id, time_filed, result_table_id, storage_cluster_id=self.storage_cluster_id
        ).delete_index()

    def update_index(self, bk_biz_id, result_table_id, update_params):
        """
        更新索引集
        """
        LogIndexSetData.objects.filter(
            index_set_id=self.index_set_id,
            result_table_id=result_table_id,
            bk_biz_id=bk_biz_id,
        ).update(**update_params)
        LogIndexSet.invalidate_grep_route_fields_snapshots([self.index_set_id, *self.data.get_parent_index_set_ids()])

    def bizs(self):
        if self.data.scenario_id in [Scenario.ES]:
            return []

        # 返回业务列表
        space_uids = (
            LogIndexSetData.objects.filter(index_set_id=self.index_set_id)
            .exclude(bk_biz_id=None)
            .values_list("space_uid", flat=True)
        )

        if not space_uids:
            return []

        return [
            {"bk_biz_id": space.bk_biz_id, "bk_biz_name": space.space_name}
            for space in Space.objects.filter(space_uid__in=space_uids)
        ]

    def indices(self):
        index_set_obj: LogIndexSet = self._get_data()
        index_set_data = index_set_obj.get_indexes(has_applied=True)
        scenario_id = index_set_obj.scenario_id
        storage_cluster_id = index_set_obj.storage_cluster_id
        index_list: list = [x.get("result_table_id") for x in index_set_data]
        if scenario_id == Scenario.LOG:
            indices_for_index = {
                table_id: indices
                for table_id, indices in StorageHandler.get_result_tables_indices(index_list).items()
                if indices
            }
            return self._indices_result(indices_for_index, index_list)
        if scenario_id == Scenario.ES:
            multi_execute_func = MultiExecuteFunc()
            for index in index_list:

                def get_indices(i):
                    return EsRoute(
                        scenario_id=scenario_id, storage_cluster_id=storage_cluster_id, indices=i
                    ).cat_indices()

                multi_execute_func.append(index, get_indices, index)
            result = multi_execute_func.run()
            return self._indices_result(result, index_list)
        ret = defaultdict(list)
        indices = EsRoute(
            scenario_id=scenario_id, storage_cluster_id=storage_cluster_id, indices=",".join(index_list)
        ).cat_indices(need_filter=False)
        indices = StorageHandler.sort_indices(indices)
        index_list.sort(key=lambda s: len(s), reverse=True)
        for index_es_info in indices:
            index_es_name: str = index_es_info.get("index")
            for index_name in index_list:
                if self._match_rt_for_index(index_es_name, index_name.replace(".", "_"), scenario_id):
                    ret[index_name].append(index_es_info)
                    break
        return self._indices_result(ret, index_list)

    @staticmethod
    def get_storage_usage_info(bk_biz_id, index_set_ids):
        """
        查询索引集存储的日用量和总用量
        """
        from apps.log_unifyquery.handler.field import UnifyQueryFieldHandler

        multi_execute_func = MultiExecuteFunc(max_workers=10)
        index_set_objs = LogIndexSet.objects.filter(index_set_id__in=index_set_ids)
        for index_set_obj in index_set_objs:
            try:
                index_set_id = index_set_obj.index_set_id
                multi_execute_func.append(
                    result_key=f"indices_info_{index_set_id}",
                    func=IndexSetHandler(index_set_id).indices,
                )

                # 获取24小时的日志条数
                current_time = arrow.now()
                params = {
                    "bk_biz_id": bk_biz_id,
                    "index_set_ids": [index_set_id],
                    "start_time": int(current_time.shift(days=-1).timestamp()),
                    "end_time": int(current_time.timestamp()),
                }
                multi_execute_func.append(
                    result_key=f"daily_count_{index_set_id}", func=UnifyQueryFieldHandler(params).get_total_count
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.exception("query storage usage info error, index_set_id->%s, reason: %s", index_set_id, e)

        indices_info_dict = {}
        daily_usage_dict = {}
        multi_result = multi_execute_func.run()
        for key, result in multi_result.items():
            field_name, _index_set_id = key.rsplit("_", maxsplit=1)
            if field_name == "indices_info":
                try:
                    # 总条数
                    total_count = sum(int(idx["stat"]["docs.count"]) for idx in result["list"])
                    # 总用量
                    total_usage = sum(int(idx["stat"]["store.size"]) for idx in result["list"])
                except ValueError:
                    total_count = total_usage = 0
                indices_info_dict.update({_index_set_id: {"total_count": total_count, "total_usage": total_usage}})
            else:
                daily_usage_dict.update({_index_set_id: result})
        result_data = []
        # 返回索引集,日用量和总用量
        for _index_set_id, item in indices_info_dict.items():
            total_count = item["total_count"]
            total_usage = item["total_usage"]
            daily_count = daily_usage_dict.get(_index_set_id, 0)
            # 计算日用量
            daily_usage = int(daily_count * (total_usage / total_count)) if total_count != 0 else 0
            result_data.append(
                {
                    "index_set_id": _index_set_id,
                    "daily_count": daily_count,
                    "total_count": total_count,
                    "daily_usage": daily_usage,
                    "total_usage": total_usage,
                }
            )
        return result_data

    def _match_rt_for_index(self, index_es_name: str, index_name: str, scenario_id: str) -> bool:
        index_re = re.compile(COMMON_LOG_INDEX_RE.format(index_name))
        if scenario_id == Scenario.BKDATA:
            index_re = re.compile(BKDATA_INDEX_RE.format(index_name))
        if index_re.match(index_es_name):
            return True
        return False

    def _indices_result(self, indices_for_index: dict, index_list: list):
        result = []
        for index in index_list:
            if index in indices_for_index:
                indices_info = indices_for_index[index]
                result.append(
                    {
                        "result_table_id": index,
                        "stat": {
                            "health": self._get_health(indices_info),
                            "pri": self._get_sum("pri", indices_info),
                            "rep": self._get_sum("rep", indices_info),
                            "docs.count": self._get_sum("docs.count", indices_info),
                            "docs.deleted": self._get_sum("docs.deleted", indices_info),
                            "store.size": self._get_sum("store.size", indices_info),
                            "pri.store.size": self._get_sum("pri.store.size", indices_info),
                        },
                        "details": indices_info,
                    }
                )
                continue
            result.append(
                {
                    "result_table_id": index,
                    "stat": {
                        "health": "--",
                        "pri": "--",
                        "rep": "--",
                        "docs.count": "--",
                        "docs.deleted": "--",
                        "store.size": 0,
                        "pri.store.size": 0,
                    },
                    "details": "--",
                }
            )
        return {"total": len(index_list), "list": result}

    def mark_favorite(self):
        index_set_obj: LogIndexSet = self._get_data()
        index_set_obj.mark_favorite(fetch_request_username())

    def cancel_favorite(self):
        index_set_obj: LogIndexSet = self._get_data()
        index_set_obj.cancel_favorite(fetch_request_username())

    @transaction.atomic()
    def update_or_create_desensitize_config(self, params: dict):
        """
        创建或更新脱敏配置
        """

        try:
            obj, created = DesensitizeConfig.objects.update_or_create(
                index_set_id=self.index_set_id, defaults={"text_fields": params["text_fields"]}
            )

            # 兼容以脱敏配置直接入库
            # 创建&更新脱敏字段配置信息 先删除在创建
            if not created:
                DesensitizeFieldConfig.objects.filter(index_set_id=self.index_set_id, rule_id=0).delete()

            if not created:
                # 更新操作 查询出当前业务下和全局的脱敏规则 包含已删除的
                rule_objs = DesensitizeRule.origin_objects.filter(
                    Q(space_uid=self.data.space_uid) | Q(is_public=True)
                ).all()
            else:
                # 创建操作 查询出当前业务下和全局的脱敏规则 不包含已删除的
                rule_objs = DesensitizeRule.objects.filter(Q(space_uid=self.data.space_uid) | Q(is_public=True)).all()

            rules_mapping = {rule_obj.id: model_to_dict(rule_obj) for rule_obj in rule_objs}

            # 构建配置直接入库批量创建参数列表
            bulk_create_list = list()
            field_names = list()
            for field_config in params["field_configs"]:
                field_name = field_config.get("field_name")
                sort_index = 0
                rule_ids = list()
                if field_name not in field_names:
                    field_names.append(field_name)
                for rule in field_config.get("rules"):
                    rule_id = rule.get("rule_id")
                    rule_state = rule.get("state")
                    model_params = {
                        "operator": "",
                        "params": "",
                        "match_pattern": "",
                    }
                    if rule_id:
                        # 根据规则状态执行不同的操作
                        if rule_state in [DesensitizeRuleStateEnum.ADD.value, DesensitizeRuleStateEnum.UPDATE.value]:
                            if rule_id not in rules_mapping:
                                raise DesensitizeRuleException(
                                    DesensitizeRuleException.MESSAGE.format(field_name=field_name, rule_id=rule_id)
                                )
                            # 读最新的配置入库
                            rule_info = rules_mapping[rule_id]
                            model_params["operator"] = rule_info["operator"]
                            model_params["params"] = rule_info["params"]
                            model_params["match_pattern"] = rule_info["match_pattern"]
                            model_params["sort_index"] = sort_index
                            DesensitizeFieldConfig.objects.update_or_create(
                                index_set_id=self.index_set_id,
                                field_name=field_name,
                                rule_id=rule_id,
                                defaults=model_params,
                            )
                        elif rule_state == DesensitizeRuleStateEnum.DELETE.value:
                            continue
                        else:
                            # 只更新优先级
                            DesensitizeFieldConfig.objects.filter(
                                index_set_id=self.index_set_id, field_name=field_name, rule_id=rule_id
                            ).update(sort_index=sort_index)
                        rule_ids.append(rule_id)

                    else:
                        bulk_create_params = {
                            "index_set_id": self.index_set_id,
                            "field_name": field_name,
                            "rule_id": 0,
                            "match_pattern": rule.get("match_pattern"),
                            "operator": rule.get("operator"),
                            "params": rule.get("params"),
                            "sort_index": sort_index,
                        }
                        bulk_create_list.append(DesensitizeFieldConfig(**bulk_create_params))

                    sort_index += 1
                if rule_ids and not created:
                    # 处理删除的字段配置 删除字段绑定库里存在但是更新时不存在的规则ID
                    DesensitizeFieldConfig.objects.filter(
                        index_set_id=self.index_set_id, field_name=field_name
                    ).exclude(rule_id__in=rule_ids).delete()
            if field_names and not created:
                # 处理删除的字段配置 删除库里存在但是更新时不存在的字段配置
                DesensitizeFieldConfig.objects.filter(index_set_id=self.index_set_id).exclude(
                    field_name__in=field_names
                ).delete()
            if bulk_create_list:
                DesensitizeFieldConfig.objects.bulk_create(bulk_create_list)
        except Exception as e:
            raise DesensitizeConfigCreateOrUpdateException(DesensitizeConfigCreateOrUpdateException.MESSAGE.format(e=e))

        return params

    def desensitize_config_retrieve(self, raise_exception=True):
        """
        脱敏配置详情
        """
        try:
            desensitize_obj = DesensitizeConfig.objects.get(index_set_id=self.index_set_id)
            desensitize_field_config_objs = DesensitizeFieldConfig.objects.filter(
                index_set_id=self.index_set_id
            ).order_by("sort_index")
        except DesensitizeConfig.DoesNotExist:
            if raise_exception:
                raise DesensitizeConfigDoseNotExistException()
            else:
                return {}

        rule_ids = set(desensitize_field_config_objs.values_list("rule_id", flat=True))
        desensitize_rule_objs = DesensitizeRule.origin_objects.filter(id__in=rule_ids)
        desensitize_rule_info = {_obj.id: model_to_dict(_obj) for _obj in desensitize_rule_objs}

        # 构建返回数据
        ret = model_to_dict(desensitize_obj)
        ret["field_configs"] = list()

        # 构建字段绑定的 rules {"field_name": [{rule_id: 1}]}
        field_info_mapping = dict()
        for _obj in desensitize_field_config_objs:
            field_name = _obj.field_name
            if field_name not in field_info_mapping:
                field_info_mapping[field_name] = list()
            _rule = model_to_dict(_obj, exclude=MODEL_TO_DICT_EXCLUDE_FIELD)

            rule_id = _rule["rule_id"]
            if rule_id:
                # 添加规则变更标识
                if int(rule_id) in desensitize_rule_info:
                    _rule["rule_name"] = desensitize_rule_info[rule_id]["rule_name"]
                    _rule["match_fields"] = desensitize_rule_info[rule_id]["match_fields"]

                if int(rule_id) not in desensitize_rule_info or desensitize_rule_info[rule_id]["is_deleted"]:
                    state = DesensitizeRuleStateEnum.DELETE.value
                    new_rule = {}
                elif (
                    _rule["operator"] != desensitize_rule_info[rule_id]["operator"]
                    or _rule["match_pattern"] != desensitize_rule_info[rule_id]["match_pattern"]
                    or sorted(_rule["params"].items()) != sorted(desensitize_rule_info[rule_id]["params"].items())
                ):
                    state = DesensitizeRuleStateEnum.UPDATE.value
                    new_rule = {
                        "rule_name": desensitize_rule_info[rule_id]["rule_name"],
                        "operator": desensitize_rule_info[rule_id]["operator"],
                        "params": desensitize_rule_info[rule_id]["params"],
                        "match_pattern": desensitize_rule_info[rule_id]["match_pattern"],
                        "match_fields": desensitize_rule_info[rule_id]["match_fields"],
                    }
                else:
                    state = DesensitizeRuleStateEnum.NORMAL.value
                    new_rule = {}
            else:
                state = DesensitizeRuleStateEnum.NORMAL.value
                new_rule = {}

            _rule["state"] = state
            _rule["new_rule"] = new_rule

            field_info_mapping[field_name].append(_rule)

        for _field_name, _rules in field_info_mapping.items():
            ret["field_configs"].append(
                {
                    "field_name": _field_name,
                    "rules": sorted(_rules, key=lambda x: x["sort_index"]),
                }
            )

        return ret

    @transaction.atomic()
    def desensitize_config_delete(self):
        """
        脱敏配置删除
        """
        DesensitizeConfig.objects.filter(index_set_id=self.index_set_id).delete()
        DesensitizeFieldConfig.objects.filter(index_set_id=self.index_set_id).delete()

    @transaction.atomic
    def add_tag(self, tag_id: int):
        """
        索引集添加标签
        """
        if tag_id in self._get_protected_tag_ids():
            raise IndexSetInnerTagOperatorException()

        index_set_obj = self._get_data(for_update=True)
        if not IndexSetTag.objects.filter(
            tag_id=tag_id,
            tag_type=TAG_TYPE_USER,
            space_uid__in=["", index_set_obj.space_uid],
        ).exists():
            raise IndexSetTagNotExistException(IndexSetTagNotExistException.MESSAGE.format(tag_id=tag_id))

        tag_ids = list(index_set_obj.tag_ids)

        if str(tag_id) not in tag_ids:
            tag_ids.append(str(tag_id))

            index_set_obj.tag_ids = tag_ids

            index_set_obj.save(update_fields=["tag_ids"])

            from apps.log_databus.handlers.scene import sync_bcs_tag_change

            sync_bcs_tag_change(index_set_obj.index_set_id, tag_id, "add")

        return

    @transaction.atomic
    def delete_tag(self, tag_id: int):
        """
        索引集删除标签
        """
        if tag_id in self._get_protected_tag_ids():
            raise IndexSetInnerTagOperatorException()

        index_set_obj = self._get_data(for_update=True)

        tag_ids = list(index_set_obj.tag_ids)

        if tag_ids and str(tag_id) in tag_ids:
            tag_ids.remove(str(tag_id))
            index_set_obj.tag_ids = tag_ids
            index_set_obj.save(update_fields=["tag_ids"])

            from apps.log_databus.handlers.scene import sync_bcs_tag_change

            sync_bcs_tag_change(index_set_obj.index_set_id, tag_id, "delete")

        return

    @staticmethod
    def create_tag(params: dict):
        """
        创建标签
        """
        space_uid = params.get("space_uid", "")
        if (
            params["name"] in list(InnerTag.get_dict_choices().values())
            or IndexSetTag.objects.filter(
                Q(tag_type=TAG_TYPE_USER, name=params["name"])
                | Q(tag_type=TAG_TYPE_INNER, name__iexact=params["name"]),
                space_uid__in=["", space_uid],
            ).exists()
        ):
            raise IndexSetTagNameExistException(IndexSetTagNameExistException.MESSAGE.format(name=params["name"]))

        obj = IndexSetTag.objects.create(
            space_uid=space_uid, name=params["name"], color=params["color"], tag_type=TAG_TYPE_USER
        )

        return model_to_dict(obj)

    @staticmethod
    def tag_list(space_uid: str):
        """
        标签列表 — 仅返回用户自定义标签和系统内置标签，不包含场景维度标签
        """
        objs = IndexSetTag.objects.filter(tag_type__in=[TAG_TYPE_USER, TAG_TYPE_INNER], space_uid__in=["", space_uid])

        ret = list()

        for obj in objs:
            _data = model_to_dict(obj)
            _data["is_built_in"] = obj.tag_type == "inner"
            _data["name"] = InnerTag.get_choice_label(obj.name)
            ret.append(_data)

        return ret

    @staticmethod
    def _get_protected_tag_ids():
        """
        获取受保护（不可由用户操作）的标签 ID 列表，包括系统内置标签和场景维度标签
        """
        return list(
            IndexSetTag.objects.filter(tag_type__in=[TAG_TYPE_INNER, TAG_TYPE_SCENE]).values_list("tag_id", flat=True)
        )

    @staticmethod
    def get_desensitize_config_state(index_set_ids: list):
        """
        获取索引集脱敏状态
        """
        if not index_set_ids:
            return {}
        index_set_exist_ids = set(
            DesensitizeFieldConfig.objects.filter(index_set_id__in=index_set_ids).values_list("index_set_id", flat=True)
        )

        ret = dict()

        for _index_set_id in set(index_set_ids):
            if _index_set_id in index_set_exist_ids:
                ret[_index_set_id] = {"is_desensitize": True}
            else:
                ret[_index_set_id] = {"is_desensitize": False}

        return ret

    @staticmethod
    def _get_health(src: list):
        health_values = [item.get("health") for item in src]
        if EsHealthStatus.RED.value in health_values:
            return EsHealthStatus.RED.value
        if EsHealthStatus.YELLOW.value in health_values:
            return EsHealthStatus.YELLOW.value
        if health_values and all(health == EsHealthStatus.GREEN.value for health in health_values):
            return EsHealthStatus.GREEN.value
        return "--"

    @staticmethod
    def _get_sum(key: str, src: list):
        # Doris 物理存储行对无等价指标返回 "--"，这类占位值不参与求和；
        # 整列都无可聚合值时继续返回 "--"，避免把「没有该指标」展示成 0
        values = []
        for item in src:
            value = item.get(key)
            if value in (None, "", "--"):
                continue
            try:
                values.append(int(value))
            except (TypeError, ValueError):
                continue
        if not values:
            return "--"
        return sum(values)

    def _get_data(self, *, for_update=False):
        try:
            objects = LogIndexSet.objects.select_for_update() if for_update else LogIndexSet.objects
            obj = objects.get(index_set_id=self.index_set_id)
        except LogIndexSet.DoesNotExist:
            raise IndexSetDoseNotExistException()
        return obj

    @property
    def scenario_id(self):
        return self.data.scenario_id

    @property
    def storage_cluster_id(self):
        return self.data.storage_cluster_id

    @property
    def space_uid(self):
        return self.data.space_uid

    @property
    def source_object(self):
        if not self.storage_cluster_id:
            return None
        cluster_info = StorageHandler(cluster_id=self.storage_cluster_id).get_cluster_info_by_id()
        return {
            "scenario_id": self.scenario_id,
            "domain_name": cluster_info.get("cluster_config").get("domain_name"),
            "cluster_id": cluster_info.get("cluster_config").get("cluster_id"),
            "cluster_name": cluster_info.get("cluster_config").get("cluster_name"),
            "port": cluster_info.get("cluster_config").get("port"),
            "username": cluster_info.get("auth_info").get("username"),
            "password": cluster_info.get("auth_info").get("password"),
        }

    @classmethod
    def get_index_set_handler(cls, scenario_id):
        try:
            return {
                Scenario.BKDATA: BkDataIndexSetHandler,
                Scenario.ES: EsIndexSetHandler,
                Scenario.LOG: LogIndexSetHandler,
            }[scenario_id]
        except KeyError:
            raise ScenarioNotSupportedException(ScenarioNotSupportedException.MESSAGE.format(scenario_id=scenario_id))

    @classmethod
    def get_storage_by_table_list(cls, indexes):
        """
        采集接入场景：通过所选的索引列表校验集群是否一致，且返回集群信息
        :param indexes:
        :return:
        """
        table_list = []
        for _index in indexes:
            if not _index.get("result_table_id"):
                raise IndexCrossClusterException()
            table_list.append(_index.get("result_table_id"))
        if not table_list:
            raise IndexListDataException()

        # 调用接口查询结果表集群信息
        table_str = ",".join(table_list)
        table_str_map = CollectorConfig.get_table_str_map_by_storage_cluster_type(table_str)

        if len(table_str_map) != 1:
            return None

        storage_cluster_type, group_table_str = next(iter(table_str_map.items()))
        storage_info = TransferApi.get_result_table_storage(
            {"result_table_list": group_table_str, "storage_type": storage_cluster_type}
        )

        # 校验所有结果表查询出的集群是否一致
        cluster_id = ""
        for _table in table_list:
            table_cluster_id = storage_info.get(_table, {}).get("cluster_config", {}).get("cluster_id")
            if not cluster_id:
                cluster_id = table_cluster_id
            if not table_cluster_id or table_cluster_id != cluster_id:
                cluster_id = None

        return cluster_id

    @classmethod
    def replace(
        cls,
        index_set_name,
        scenario_id,
        view_roles,
        indexes,
        bk_app_code,
        space_uid=None,
        storage_cluster_id=None,
        category_id=None,
        collector_config_id=None,
        is_trace_log=False,
        time_field=None,
        time_field_type=None,
        time_field_unit=None,
        target_fields=None,
        sort_fields=None,
    ):
        # 检查索引集是否存在
        index_set_obj = LogIndexSet.objects.filter(space_uid=space_uid, index_set_name=index_set_name).first()
        if index_set_obj and index_set_obj.source_app_code != bk_app_code:
            raise IndexSetSourceException()

        index_set_handler = cls.get_index_set_handler(scenario_id)
        view_roles = []

        # 更新索引集
        if index_set_obj:
            index_set = index_set_handler(
                index_set_name,
                space_uid,
                storage_cluster_id,
                view_roles,
                indexes=indexes,
                category_id=category_id,
                is_trace_log=is_trace_log,
                time_field=time_field,
                time_field_type=time_field_type,
                time_field_unit=time_field_unit,
                bk_app_code=bk_app_code,
                target_fields=target_fields,
                sort_fields=sort_fields,
            ).update_index_set(index_set_obj)

            # add user_operation_record
            operation_record = {
                "username": get_request_username(),
                "space_uid": space_uid,
                "record_type": UserOperationTypeEnum.INDEX_SET,
                "record_sub_type": scenario_id,
                "record_object_id": index_set_obj.index_set_id,
                "action": UserOperationActionEnum.REPLACE_UPDATE,
                "params": {
                    "index_set_name": index_set_name,
                    "space_uid": space_uid,
                    "view_roles": view_roles,
                    "indexes": indexes,
                    "category_id": category_id,
                    "is_trace_log": is_trace_log,
                    "storage_cluster_id": storage_cluster_id,
                    "time_field": time_field,
                    "time_field_type": time_field_type,
                    "time_field_unit": time_field_unit,
                    "bk_app_code": bk_app_code,
                    "scenario_id": scenario_id,
                    "target_fields": target_fields,
                    "sort_fields": sort_fields,
                },
            }
            user_operation_record.delay(operation_record)

            return index_set

        # 创建索引集
        if scenario_id == Scenario.BKDATA:
            storage_cluster_id = None
        elif scenario_id == Scenario.ES:
            pass
        else:
            storage_cluster_id = cls.get_storage_by_table_list(indexes)
        index_set = index_set_handler(
            index_set_name,
            space_uid,
            storage_cluster_id,
            view_roles,
            indexes,
            category_id,
            collector_config_id,
            is_trace_log=is_trace_log,
            time_field=time_field,
            time_field_type=time_field_type,
            time_field_unit=time_field_unit,
            bk_app_code=bk_app_code,
        ).create_index_set()

        # add user_operation_record
        operation_record = {
            "username": get_request_username(),
            "space_uid": space_uid,
            "record_type": UserOperationTypeEnum.INDEX_SET,
            "record_sub_type": scenario_id,
            "record_object_id": index_set.index_set_id,
            "action": UserOperationActionEnum.REPLACE_CREATE,
            "params": {
                "index_set_name": index_set_name,
                "space_uid": space_uid,
                "view_roles": view_roles,
                "indexes": indexes,
                "category_id": category_id,
                "collector_config_id": collector_config_id,
                "is_trace_log": is_trace_log,
                "storage_cluster_id": storage_cluster_id,
                "time_field": time_field,
                "time_field_type": time_field_type,
                "time_field_unit": time_field_unit,
                "bk_app_code": bk_app_code,
                "scenario_id": scenario_id,
            },
        }
        # 审计任务投递失败不应回滚已完成提交的索引集更新事务
        try:
            user_operation_record.delay(operation_record)
        except Exception as err:  # pylint: disable=broad-except
            logger.exception(
                "[index_set.%s] enqueue user_operation_record failed, index_set_id=%s, error=%s",
                operation_record.get("action"),
                operation_record.get("record_object_id"),
                err,
            )

        return index_set

    @staticmethod
    def fetch_user_search_index_set(params):
        """
        根据创建者、空间唯一标识、时间范围、限制条数获取某用户最近查询的索引集
        """
        username = params["username"]
        space_uid = params.get("space_uid")
        start_time = params.get("start_time")
        end_time = params.get("end_time")
        limit = params["limit"]
        if not start_time:
            history_obj = UserIndexSetSearchHistory.objects.filter(
                is_deleted=False, search_type="default", created_by=username
            ).order_by("-created_at")
        else:
            tz_info = pytz.timezone(get_local_param("time_zone", settings.TIME_ZONE))
            start_time = arrow.get(start_time).to(tz=tz_info).datetime
            end_time = arrow.get(end_time).to(tz=tz_info).datetime
            history_obj = UserIndexSetSearchHistory.objects.filter(
                is_deleted=False, search_type="default", created_at__range=[start_time, end_time], created_by=username
            ).order_by("-created_at")
        history_data = list(history_obj.values("index_set_id", "created_at", "params", "duration"))
        index_set_ids = [history["index_set_id"] for history in history_data]
        detail_by_index_set_id = {
            detail["index_set_id"]: detail
            for detail in LogIndexSet.objects.filter(index_set_id__in=index_set_ids, is_active=True).values(
                "index_set_id", "index_set_name", "space_uid"
            )
        }
        return_data = []
        for history in history_data:
            detail = detail_by_index_set_id.get(history["index_set_id"])
            if not detail or (space_uid and space_uid != detail["space_uid"]):
                continue
            search_data = {
                "index_set_id": history["index_set_id"],
                "created_at": history["created_at"],
                "params": history["params"],
                "duration": history["duration"],
                "index_set_name": detail["index_set_name"],
                "space_uid": detail["space_uid"],
            }
            return_data.append(search_data)
        return_data = return_data[: int(limit)]
        return return_data

    @staticmethod
    def fetch_user_favorite_index_set(params):
        """
        根据创建者、空间唯一标识、限制条数获取某用户收藏的索引集
        """
        username = params["username"]
        space_uid = params.get("space_uid")
        limit = params.get("limit")
        index_set_ids = list(IndexSetUserFavorite.fetch_user_favorite_index_set(username=username))
        index_set_obj = LogIndexSet.objects.filter(index_set_id__in=index_set_ids, is_active=True)
        if space_uid:
            index_set_obj = index_set_obj.filter(space_uid=space_uid)
        index_set_data = list(index_set_obj.values("index_set_id", "index_set_name", "created_at", "space_uid"))
        if limit:
            index_set_data = index_set_data[: int(limit)]
        return index_set_data

    @staticmethod
    def get_space_info(index_set_id):
        """
        根据索引集ID获取空间信息
        """
        index_set_obj = LogIndexSet.objects.filter(index_set_id=index_set_id).first()
        if not index_set_obj:
            raise BaseSearchIndexSetException(BaseSearchIndexSetException.MESSAGE.format(index_set_id=index_set_id))
        space = SpaceApi.get_space_detail(space_uid=index_set_obj.space_uid)

        return {
            "id": space.id,
            "space_type_id": space.space_type_id,
            "space_id": space.space_id,
            "space_name": space.space_name,
            "space_uid": space.space_uid,
            "space_code": space.space_code,
            "bk_biz_id": space.bk_biz_id,
            "time_zone": space.extend.get("time_zone") or "Asia/Shanghai",
            "bk_tenant_id": space.bk_tenant_id,
        }

    @classmethod
    def query_by_bk_data_id(cls, bk_data_id):
        collector_config = CollectorConfig.objects.filter(bk_data_id=bk_data_id).first()
        if not collector_config:
            raise DataIDNotExistException(DataIDNotExistException.MESSAGE.format(bk_data_id=bk_data_id))
        index_set_obj = LogIndexSet.objects.filter(index_set_id=collector_config.index_set_id).first()
        if not index_set_obj:
            raise BaseSearchIndexSetException(
                BaseSearchIndexSetException.MESSAGE.format(index_set_id=collector_config.index_set_id)
            )
        return {
            "index_set_id": index_set_obj.index_set_id,
            "index_set_name": index_set_obj.index_set_name,
            "space_uid": index_set_obj.space_uid,
            "collector_config_id": collector_config.collector_config_id,
            "collector_config_name": collector_config.collector_config_name,
        }

    @staticmethod
    def get_rt_alias_settings(index_set_id, alias_settings, *, required_table_ids: set[str] | None = None):
        return UnifyQueryMappingHandler.get_rt_alias_settings(
            index_set_id, alias_settings, required_table_ids=required_table_ids
        )

    @transaction.atomic()
    def update_alias_settings(self, alias_settings):
        # 纳秒字段别名不支持用户修改
        alias_settings = [alias for alias in alias_settings if alias.get("field_name") != "dtEventTimeStampNanos"]
        is_doris = str(IndexSetTag.get_tag_id("Doris", tag_type=TAG_TYPE_INNER)) in list(self.data.tag_ids)
        multi_execute_func = MultiExecuteFunc()
        if not is_doris:
            query_alias_mappings, alias_field_map = self.get_rt_alias_settings(self.index_set_id, alias_settings)

            # 检查同名别名的字段rt列表是否有交集
            for query_alias, fields in alias_field_map.items():
                if len(fields) <= 1:
                    continue  # 单个字段无需检查

                # 使用集合操作检查所有rt列表是否有交集
                all_rt_sets = [set(field["rt_list"]) for field in fields]
                union_rt = set().union(*all_rt_sets)

                # 如果所有rt集合的总大小小于各集合大小的总和，说明有交集
                if len(union_rt) < sum(len(rt_set) for rt_set in all_rt_sets):
                    conflict_info = []
                    for field in fields:
                        conflict_info.append(
                            {
                                "field_name": field["field_name"],
                                "query_alias": query_alias,
                                "result_tables": field["rt_list"],
                            }
                        )
                    raise IndexSetAliasSettingsException(
                        IndexSetAliasSettingsException.MESSAGE.format(conflict_info=conflict_info)
                    )

            self.data.query_alias_settings = alias_settings
            self.data.save()
            if self.data.is_group:
                try:
                    BaseIndexSetHandler.sync_router(
                        self.data,
                        raise_exception=True,
                        alias_mappings_by_id={self.data.index_set_id: query_alias_mappings} if alias_settings else None,
                    )
                except PlatformIndexRouterSyncException as exc:
                    reason = _("索引组 [ID:{index_set_id}] 别名下发失败，请重试").format(index_set_id=self.index_set_id)
                    raise CreateOrUpdateLogRouterException(
                        CreateOrUpdateLogRouterException.MESSAGE.format(reason=reason)
                    ) from exc
                return {"index_set_id": self.index_set_id}
            objs = self.data.get_log_index_set_data()
            collector_rts = list(CollectorConfig.objects.filter(is_nanos=True).values_list("table_id", flat=True))
            for obj in objs:
                result_table_id = obj.result_table_id
                query_alias_settings = query_alias_mappings.get(result_table_id, [])
                # 为纳秒字段新增别名
                if obj.result_table_id in collector_rts:
                    query_alias_settings.append(
                        {"field_name": "dtEventTimeStampNanos", "query_alias": "dtEventTimeStamp"}
                    )
                multi_execute_func.append(
                    result_key=result_table_id,
                    func=TransferApi.create_or_update_log_router,
                    params={
                        "table_id": BaseIndexSetHandler.get_rt_id(self.index_set_id, result_table_id.replace(".", "_")),
                        "query_alias_settings": query_alias_settings,
                        "space_type": self.data.space_uid.split("__")[0],
                        "space_id": self.data.space_uid.split("__")[-1],
                        "data_label": BaseIndexSetHandler.get_data_label(self.index_set_id),
                    },
                )

        if doris_table_id := self.data.doris_table_id:
            for doris_result_table in doris_table_id.split(","):
                doris_result_table = doris_result_table.rsplit(".", maxsplit=1)[0]
                analysis_params = {
                    "query_alias_settings": alias_settings,
                    "space_type": self.data.space_uid.split("__")[0],
                    "space_id": self.data.space_uid.split("__")[-1],
                    "storage_type": "doris",
                    "source_type": "bkdata",
                    "bkbase_table_id": doris_result_table,
                    "data_label": f"bklog_index_set_{self.index_set_id}_analysis",
                    "table_id": f"bklog_index_set_{self.index_set_id}_{doris_result_table}.__analysis__",
                    "need_create_index": False,
                }
                # 首次创建路由时不带 cluster_id 会落到默认 Doris 集群；
                # 集群解析不出来时仍要下发别名配置，此时 metadata 会沿用路由上已有的集群
                cluster_id = DorisClusterHandler.get_cluster_id(bkbase_table_id=doris_result_table)
                if cluster_id:
                    analysis_params["cluster_id"] = cluster_id
                else:
                    logger.warning(
                        "update doris router of index set(%s) without cluster id: storage cluster of %s is unknown",
                        self.index_set_id,
                        doris_result_table,
                    )
                # Doris图表分析路由接入
                multi_execute_func.append(
                    result_key=self.data.index_set_id,
                    func=TransferApi.create_or_update_log_router,
                    params=analysis_params,
                )
                if is_doris:
                    doris_params = analysis_params.copy()
                    doris_params["data_label"] = f"bklog_index_set_{self.index_set_id}"
                    doris_params["table_id"] = f"bklog_index_set_{self.index_set_id}_{doris_result_table}.__doris__"
                    # Doris存储路由接入
                    multi_execute_func.append(
                        result_key=self.data.index_set_id,
                        func=TransferApi.create_or_update_log_router,
                        params=doris_params,
                    )
        multi_result = multi_execute_func.run(return_exception=True)
        for ret in multi_result.values():
            if isinstance(ret, Exception):
                # 子查询异常
                logger.exception("create or update index set(%s) es router failed：%s", self.index_set_id, ret)
                raise CreateOrUpdateLogRouterException(
                    CreateOrUpdateLogRouterException.MESSAGE.format(
                        reason=f"create or update index set({self.index_set_id}) es router failed：{ret}"
                    )
                )

        # 聚类结果表是独立的一条路由，不会随源表路由一起刷新。
        # 不在这里同步，用户改完别名要等到下一次聚类 flow 变更才生效。
        # 必须传当前入口索引集 ID：聚类路由按入口 ID 注册，归一到原始索引集会污染另一条路由。
        # 别名显式传下去：带 Doris 标签的索引集走不到上面的 save，回读数据库只能拿到旧值。
        from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler

        DataFlowHandler.sync_clustered_route(
            index_set_id=self.index_set_id,
            query_alias_settings=alias_settings,
        )
        return {"index_set_id": self.index_set_id}

    def add_to_parent_index_sets(self, parent_index_set_ids: list[int]):
        """
        批量添加到归属索引集中
        """

        # 检查所有父索引集是否存在
        child_space_uid = self.data.space_uid
        parents = list(LogIndexSet.objects.filter(index_set_id__in=parent_index_set_ids, is_group=True))
        # 同空间父组直接放行，跨空间父组需把子索引集空间作为关联空间（与索引组列表的可见范围一致）；
        # 其余按不存在处理，避免泄露其他空间索引组的存在。仅在存在跨空间父组时查询关联空间。
        allowed_space_uids = {child_space_uid} | {
            space_uid
            for space_uid in {parent.space_uid for parent in parents} - {child_space_uid}
            if child_space_uid in self.get_all_related_space_uids(space_uid)
        }
        parent_index_sets = [parent for parent in parents if parent.space_uid in allowed_space_uids]
        existing_parent_ids = {index_set.index_set_id for index_set in parent_index_sets}
        missing_parents = set(parent_index_set_ids) - existing_parent_ids
        if missing_parents:
            raise ParentIndexSetNotExistException(
                ParentIndexSetNotExistException.MESSAGE.format(
                    parent_index_set_id=",".join(str(pid) for pid in missing_parents)
                )
            )

        # 创建关联关系，排除已存在的
        created_parent_ids = set(self.data.get_parent_index_set_ids())
        to_create = [
            LogIndexSetData(
                index_set_id=pid,
                result_table_id=self.index_set_id,
                scenario_id=self.scenario_id,
                bk_biz_id=space_uid_to_bk_biz_id(self.space_uid),
                type=IndexSetDataType.INDEX_SET.value,
                apply_status=LogIndexSetData.Status.NORMAL,
            )
            for pid in parent_index_set_ids
            if pid not in created_parent_ids
        ]
        if to_create:
            LogIndexSetData.objects.bulk_create(to_create)
            LogIndexSet.invalidate_grep_route_fields_snapshots([parent.index_set_id for parent in parent_index_sets])
            if self.data.is_active:
                BaseIndexSetHandler.sync_router(list(parent_index_sets))

    def remove_from_parent_index_sets(self, parent_index_set_ids: list[int]):
        """
        批量从归属索引集中移除
        """
        if not parent_index_set_ids:
            return
        LogIndexSetData.objects.filter(
            index_set_id__in=parent_index_set_ids,
            result_table_id=self.index_set_id,
        ).delete()
        LogIndexSet.invalidate_grep_route_fields_snapshots(parent_index_set_ids)
        # 无论被移除子索引集是否处于启用状态，只要发生父组解绑就应在事务提交后按剩余成员重算父组路由
        BaseIndexSetHandler.schedule_sync_router_by_ids(parent_index_set_ids)

    def update_parent_index_sets(self, new_parent_index_set_ids: list | None):
        """
        更新归属索引集
        """
        # 为空列表时代表清空归属索引集，为None时不做处理
        if new_parent_index_set_ids is None:
            return
        current_parent_index_set_ids = set(self.data.get_parent_index_set_ids())
        new_parent_index_set_ids = set(new_parent_index_set_ids)

        to_create = new_parent_index_set_ids - current_parent_index_set_ids
        to_delete = current_parent_index_set_ids - new_parent_index_set_ids

        if to_create:
            self.add_to_parent_index_sets(list(to_create))
        if to_delete:
            self.remove_from_parent_index_sets(list(to_delete))


class BaseIndexSetHandler:
    scenario_id = None

    def __init__(
        self,
        index_set_name,
        space_uid,
        storage_cluster_id,
        view_roles,
        indexes=None,
        category_id=None,
        collector_config_id=None,
        is_trace_log=None,
        time_field=None,
        time_field_type=None,
        time_field_unit=None,
        action=None,
        bk_app_code=None,
        username="",
        bcs_project_id=0,
        is_editable=True,
        target_fields=None,
        sort_fields=None,
        bcs_cluster_id=None,
        parent_index_set_ids=None,
        parent_index_set_names=None,
        is_platform_index=None,
        platform_index_visibility=None,
        platform_index_filter=None,
    ):
        super().__init__()

        self.index_set_name = index_set_name
        self.space_uid = space_uid
        self.storage_cluster_id = storage_cluster_id
        self.view_roles = view_roles

        self.is_trace_log = is_trace_log

        if not indexes:
            indexes = []
        self.indexes = indexes
        self.bkdata_project_id = None
        self.index_set_obj = None
        self.collector_config_id = collector_config_id
        self.category_id = category_id
        self.bk_app_code = bk_app_code
        self.username = username
        self.bcs_project_id = bcs_project_id
        self.is_editable = is_editable
        self.bcs_cluster_id = bcs_cluster_id
        self.parent_index_set_ids = parent_index_set_ids
        self.parent_index_set_names = parent_index_set_names

        # time_field
        self.time_field, self.time_field_type, self.time_field_unit = self.init_time_field(
            self.scenario_id,
            time_field,
            time_field_type,
            time_field_unit,
            action,
        )

        # 上下文、实时日志定位字段 排序字段
        self.target_fields = target_fields if target_fields else []
        self.sort_fields = sort_fields if sort_fields else []
        self.target_fields_raw = target_fields
        self.sort_fields_raw = sort_fields

        # 平台级索引集
        self.is_platform_index = is_platform_index
        self.platform_index_visibility = platform_index_visibility
        self.platform_index_filter = platform_index_filter

    @staticmethod
    def init_time_field(scenario_id, time_field, time_field_type, time_field_unit, action=None):
        if scenario_id == Scenario.BKDATA:
            time_field = DEFAULT_TIME_FIELD
            time_field_type = TimeFieldTypeEnum.DATE.value
            time_field_unit = TimeFieldUnitEnum.MILLISECOND.value
        elif scenario_id == Scenario.LOG:
            time_field = DEFAULT_TIME_FIELD
            time_field_type = TimeFieldTypeEnum.DATE.value
            time_field_unit = TimeFieldUnitEnum.MILLISECOND.value
        elif scenario_id == Scenario.ES and action != "delete":
            if not time_field:
                raise SearchUnKnowTimeField()
            if time_field_type in [TimeFieldTypeEnum.LONG.value]:
                if not time_field_unit:
                    raise SearchUnKnowTimeField()
        return time_field, time_field_type, time_field_unit

    def create_index_set(self):
        """
        创建索引集
        """
        self.pre_create()
        logger.info(f"[create_index_set]pre_create index_set_name=>{self.index_set_name}")

        index_set = self.create()
        logger.info(f"[create_index_set]create index_set_name=>{self.index_set_name}")

        self.post_create(index_set)
        logger.info(f"[create_index_set]post_create index_set_name=>{self.index_set_name}")
        return index_set

    def update_index_set(self, index_set_obj, *, preserve_active=False):
        """
        更新索引集
        :param index_set_obj: 索引集对象
        """
        self.index_set_obj = index_set_obj

        self.pre_update()
        logger.info(f"[update_index_set]pre_update index_set_name=>{self.index_set_name}")

        index_set = self.update(preserve_active=preserve_active)
        logger.info(f"[update_index_set]update index_set_name=>{self.index_set_name}")

        self.post_update(index_set)
        logger.info(f"[update_index_set]post_update index_set_name=>{self.index_set_name}")
        return index_set

    @staticmethod
    def get_index_group(index_set_id):
        group = LogIndexSet.objects.filter(is_group=True, index_set_id=index_set_id).first()
        if not group:
            raise IndexGroupNotExistException()
        return group

    @classmethod
    @transaction.atomic
    def delete_index_group(cls, index_set_id):
        group = cls.get_index_group(index_set_id)
        LogIndexSetData.objects.filter(index_set_id=index_set_id).delete()
        group.delete()
        schedule_group_clustering_route_sync([index_set_id])

    def delete_index_set(self, index_set_obj):
        """
        删除索引集
        :param index_set_obj: 索引集对象
        """
        if index_set_obj.is_group:
            return self.delete_index_group(index_set_obj.index_set_id)

        self.index_set_obj = index_set_obj

        self.pre_delete()
        self.delete()
        self.post_delete(index_set=index_set_obj)

    def pre_create(self):
        """
        创建前检查
        1.检查trace结构是否符合
        :return:
        """
        if self.is_trace_log:
            self.is_trace_log_pre_check()

    @staticmethod
    def _schedule_index_sync(task, index_set_id):
        """仅在本地写入提交后刷新索引集，单个队列投递失败不影响其他回调。"""

        def enqueue():
            try:
                task.delay(index_set_id)
            except Exception:
                logger.exception("Failed to enqueue %s for index_set_id=%s", task.name, index_set_id)

        transaction.on_commit(enqueue)

    def create(self):
        tag_ids = []
        if self.bcs_cluster_id:
            # 为k8s容器添加默认标签
            tag_id = IndexSetTag.get_tag_id(name=self.bcs_cluster_id, space_uid=self.space_uid)
            tag_ids.append(str(tag_id))

        # 创建索引集
        self.index_set_obj = LogIndexSet.objects.create(
            index_set_name=self.index_set_name,
            space_uid=self.space_uid,
            scenario_id=self.scenario_id,
            view_roles=self.view_roles,
            bkdata_project_id=self.bkdata_project_id,
            collector_config_id=self.collector_config_id,
            storage_cluster_id=self.storage_cluster_id,
            category_id=self.category_id,
            is_trace_log=self.is_trace_log,
            time_field=self.time_field,
            time_field_type=self.time_field_type,
            time_field_unit=self.time_field_unit,
            source_app_code=self.bk_app_code,
            bcs_project_id=self.bcs_project_id,
            is_editable=self.is_editable,
            target_fields=self.target_fields,
            sort_fields=self.sort_fields,
            tag_ids=tag_ids if tag_ids else "",
            is_platform_index=True if self.is_platform_index else False,
            platform_index_visibility=self.platform_index_visibility if self.is_platform_index else None,
            platform_index_filter=self.platform_index_filter if self.is_platform_index else None,
        )
        logger.info(
            f"[create_index_set][{self.index_set_obj.index_set_id}]index_set_name => {self.index_set_name}, indexes => {len(self.indexes)}"
        )

        # 创建索引集的同时添加索引
        for index in self.indexes:
            _scenario_id = index.get("scenario_id") or self.scenario_id
            _storage_cluster_id = index.get("storage_cluster_id") or self.storage_cluster_id
            IndexSetHandler(index_set_id=self.index_set_obj.index_set_id).add_index(
                bk_biz_id=index["bk_biz_id"],
                result_table_id=index["result_table_id"],
                scenario_id=_scenario_id,
                storage_cluster_id=_storage_cluster_id,
                time_field=index.get("time_field") or self.time_field,
                time_field_type=index.get("time_field_type") or self.time_field_type,
                time_field_unit=index.get("time_field_unit") or self.time_field_unit,
            )

        from apps.log_databus.handlers.collector.base import CollectorHandler

        self.parent_index_set_ids = CollectorHandler.obtain_parent_index_set_ids(
            self.parent_index_set_ids, self.parent_index_set_names, space_uid=self.space_uid, is_update=False
        )

        # 将索引集添加到归属索引集(索引组)中
        if self.parent_index_set_ids:
            IndexSetHandler(index_set_id=self.index_set_obj.index_set_id).add_to_parent_index_sets(
                self.parent_index_set_ids
            )

        # 更新字段快照
        self._schedule_index_sync(sync_single_index_set_mapping_snapshot, self.index_set_obj.index_set_id)
        return self.index_set_obj

    @staticmethod
    def get_rt_id(index_set_id, result_table_id):
        return get_index_set_rt_id(index_set_id, result_table_id)

    @staticmethod
    def get_data_label(index_set_id, clustered_rt=False):
        return get_index_set_data_label(index_set_id, clustered_rt)

    def post_create(self, index_set):
        # 新建授权
        Permission(username=self.username).grant_creator_action(
            resource=ResourceEnum.INDICES.create_simple_instance(
                index_set.index_set_id, attribute={"name": index_set.index_set_name}
            ),
            creator=index_set.created_by,
        )
        self.sync_router(index_set)
        return True

    @staticmethod
    def _set_table_info_is_enabled(router_params: dict):
        """bulk_create_or_update_log_router 要求每个 table_info 项显式声明 is_enable。"""
        if not router_params:
            return
        for item in router_params.get("table_info") or []:
            if isinstance(item, dict):
                item["is_enable"] = True

    @staticmethod
    def resolve_router_space_type(index_set: LogIndexSet) -> str:
        """
        把可见范围里的空间类型翻译成 metadata 认识的 query_router_config.space_type。

        可见范围里的空间类型是多值列表，而 query_router_config 只收单值，因此只有恰好一个
        且 metadata 支持时才下推；多值、bcs、未按空间类型配置的一律回落 all。回落只会让
        metadata 多算几个空间的路由，不会放宽数据面：可见性由 is_platform_index_visible 把关，
        且注入的 filter 是各空间自己的取值，未授权空间查出来是空集。
        """
        visibility = index_set.platform_index_visibility or {}
        if visibility.get("type") != PlatformIndexVisibleType.BIZ_ATTR.value:
            return ROUTER_SPACE_TYPE_ALL
        label_values = (visibility.get("bk_biz_labels") or {}).get(SpacePropertyEnum.SPACE_TYPE.value) or []
        if len(label_values) != 1 or label_values[0] not in METADATA_ROUTER_SPACE_TYPES:
            return ROUTER_SPACE_TYPE_ALL
        return label_values[0]

    @classmethod
    def build_query_router_config_option(cls, index_set: LogIndexSet) -> dict | None:
        """
        平台级索引集下发跨空间路由过滤条件，metadata 据此按查询空间往路由里注入 filters。
        """
        if not index_set.is_platform_index:
            return None
        platform_index_filter = index_set.platform_index_filter or {}
        filter_key = platform_index_filter.get("field")
        filter_value = platform_index_filter.get("value_ref")
        if not filter_key or filter_value not in PlatformIndexFilterValueRef.get_dict_choices():
            # metadata 对非法配置只记 warning 并跳过，不写比写坏更安全：filter_key 为空会被回落成 bk_biz_id
            logger.warning(
                "skip query_router_config of index set(%s): invalid platform_index_filter %s",
                index_set.index_set_id,
                platform_index_filter,
            )
            return None
        return {
            "name": QUERY_ROUTER_CONFIG_OPTION_NAME,
            "value_type": "dict",
            "value": json.dumps(
                {
                    "space_type": cls.resolve_router_space_type(index_set),
                    "filter_key": filter_key,
                    "filter_value": filter_value,
                }
            ),
        }

    @staticmethod
    def _resolve_table_storage_cluster(index_set: LogIndexSet, obj: LogIndexSetData) -> tuple[int, dict, bool]:
        """解析子表路由使用的存储集群，子表集群失效时回退到所属索引集的集群。

        仅做读时解析，不修改 ``LogIndexSetData``。子表与其所属索引集的存储集群
        均无法解析时抛出 ``StorageNotExistException``。

        :param index_set: 子表所属索引集
        :param obj: 索引集明细记录
        :return: (实际使用的存储集群ID, 集群信息, 是否使用了索引集集群回退)
        :raises StorageNotExistException: 子表及所属索引集的存储集群均不存在
        """
        try:
            cluster_info = StorageHandler(cluster_id=obj.storage_cluster_id).get_cluster_info_by_id()
            return obj.storage_cluster_id, cluster_info, False
        except StorageNotExistException:
            fallback_cluster_id = index_set.storage_cluster_id
            if not fallback_cluster_id or fallback_cluster_id == obj.storage_cluster_id:
                raise
            fallback_info = StorageHandler(cluster_id=fallback_cluster_id).get_cluster_info_by_id()
            return fallback_cluster_id, fallback_info, True

    @classmethod
    def get_index_set_table_info_list(
        cls,
        index_set: LogIndexSet,
        is_analysis=False,
        parent_index_set: LogIndexSet = None,
        rt_alias_mappings=None,
        for_field_enum=False,
        raise_on_invalid_storage: bool = True,
        skipped_invalid_tables: list | None = None,
    ):
        """
        生成路由表信息。

        ``for_field_enum=True`` 时仅保留决定 ``table_id`` 集合的分支，跳过集群解析、
        别名与 options 拼装等无关处理，供后端字段快照刷新使用。

        子表存储集群不存在时优先回退到所属索引集的 ``storage_cluster_id``（所有调用方均适用）；
        主子表存储集群均不可用时，``raise_on_invalid_storage=True`` 抛出
        ``StorageNotExistException``，为 ``False`` 时记录错误日志并跳过该失效子表。
        跳过时若提供 ``skipped_invalid_tables``，会将失效子表信息追加到该列表，
        供调用方判断是否全部子表因集群失效被跳过。
        """
        table_info_list = []
        # 索引组场景下使用索引组ID生成table_id，否则使用当前索引集ID
        effective_index_set_id = parent_index_set.index_set_id if parent_index_set else index_set.index_set_id
        # 路由过滤条件必须取和 table_id 同一个主体：索引组场景下表是挂在组上的，
        # 读子索引集会让组的表被子索引集的配置左右
        query_router_config_option = (
            None if for_field_enum else cls.build_query_router_config_option(parent_index_set or index_set)
        )
        # 索引组场景下使用索引组别名配置
        effective_alias_settings = (
            parent_index_set.query_alias_settings if parent_index_set else index_set.query_alias_settings
        )
        # Doris路由或图表分析路由
        is_doris = str(IndexSetTag.get_tag_id("Doris", tag_type=TAG_TYPE_INNER)) in list(index_set.tag_ids)
        if is_doris or is_analysis:
            db_doris_table_id = index_set.doris_table_id
            is_manual_connect_doris = True if index_set.support_doris and db_doris_table_id else False
            if not is_manual_connect_doris:
                return table_info_list
            for doris_table_id in db_doris_table_id.split(","):
                bkbase_table_id = doris_table_id.rsplit(".", maxsplit=1)[0]
                doris_table_info = {
                    "storage_type": "doris",
                    "bkbase_table_id": bkbase_table_id,
                    "table_id": f"bklog_index_set_{effective_index_set_id}_{bkbase_table_id}.__doris__",
                    "source_type": "bkdata",
                    "need_create_index": False,
                    "query_alias_settings": [],
                }
                # 首次创建路由时不带 cluster_id 会落到默认 Doris 集群，查询会打到错误的集群；
                # 集群解析不出来时也不能把这张表从下发列表里摘掉，否则 metadata 会清空它的 data_label，
                # 已建好的路由反而失效，此时交给 metadata 沿用路由上已有的集群
                cluster_id = None
                if not for_field_enum:
                    cluster_id = DorisClusterHandler.get_cluster_id(bkbase_table_id=bkbase_table_id)
                if cluster_id:
                    doris_table_info["cluster_id"] = cluster_id
                elif not for_field_enum:
                    logger.warning(
                        "create doris router of index set(%s) without cluster id: storage cluster of %s is unknown",
                        index_set.index_set_id,
                        bkbase_table_id,
                    )
                if is_analysis:
                    doris_table_info["table_id"] = (
                        f"bklog_index_set_{effective_index_set_id}_{bkbase_table_id}.__analysis__"
                    )
                if not for_field_enum:
                    if effective_alias_settings:
                        doris_table_info["query_alias_settings"] = copy.deepcopy(effective_alias_settings)
                    if query_router_config_option:
                        doris_table_info["options"] = [copy.deepcopy(query_router_config_option)]
                table_info_list.append(doris_table_info)
            return table_info_list
        # ES路由
        objs = LogIndexSetData.objects.filter(index_set_id=index_set.index_set_id)
        for obj in objs:
            table_info = {
                "table_id": cls.get_rt_id(effective_index_set_id, obj.result_table_id),
                "index_set": obj.result_table_id.replace(".", "_"),
                "source_type": obj.scenario_id,
                "cluster_id": obj.storage_cluster_id,
            }
            if not for_field_enum:
                time_field = obj.time_field or index_set.time_field
                time_field_type = obj.time_field_type or index_set.time_field_type
                table_info["options"] = [
                    {
                        "name": "time_field",
                        "value_type": "dict",
                        "value": json.dumps(
                            {
                                "name": time_field,
                                "type": time_field_type,
                                "unit": obj.time_field_unit or index_set.time_field_unit
                                if time_field_type != TimeFieldTypeEnum.DATE.value
                                else TimeFieldUnitEnum.MILLISECOND.value,
                            }
                        ),
                    },
                    {
                        "name": "need_add_time",
                        "value_type": "bool",
                        "value": json.dumps(obj.scenario_id != Scenario.ES),
                    },
                ]
                if query_router_config_option:
                    table_info["options"].append(copy.deepcopy(query_router_config_option))

            if obj.storage_cluster_id and not for_field_enum:
                index_group_id = parent_index_set.index_set_id if parent_index_set else None
                try:
                    cluster_id, cluster_info, used_fallback = cls._resolve_table_storage_cluster(index_set, obj)
                except StorageNotExistException:
                    action = "raise" if raise_on_invalid_storage else "skip_result_table"
                    logger.error(
                        "storage cluster unavailable for result table: index_group_id=%s, index_set_id=%s, "
                        "result_table_id=%s, storage_cluster_id=%s, index_set_storage_cluster_id=%s, action=%s",
                        index_group_id,
                        index_set.index_set_id,
                        obj.result_table_id,
                        obj.storage_cluster_id,
                        index_set.storage_cluster_id,
                        action,
                    )
                    if raise_on_invalid_storage:
                        raise
                    if skipped_invalid_tables is not None:
                        skipped_invalid_tables.append(
                            {
                                "index_set_id": index_set.index_set_id,
                                "result_table_id": obj.result_table_id,
                                "storage_cluster_id": obj.storage_cluster_id,
                            }
                        )
                    continue
                if used_fallback:
                    logger.warning(
                        "storage cluster fallback for result table: index_group_id=%s, index_set_id=%s, "
                        "result_table_id=%s, storage_cluster_id=%s, fallback_storage_cluster_id=%s, "
                        "action=fallback_to_index_set_storage_cluster",
                        index_group_id,
                        index_set.index_set_id,
                        obj.result_table_id,
                        obj.storage_cluster_id,
                        cluster_id,
                    )
                table_info["cluster_id"] = cluster_id
                table_info["storage_type"] = cluster_info["cluster_type"]

            alias_settings_resolved = rt_alias_mappings is None or obj.result_table_id in rt_alias_mappings
            if not for_field_enum:
                # 只有确认拿到该 RT 的字段信息后，才显式下发别名配置；
                # 查询失败的 RT 省略该字段，避免 metadata 清理已有别名。
                if rt_alias_mappings is None:
                    table_info["query_alias_settings"] = copy.deepcopy(effective_alias_settings or [])
                elif alias_settings_resolved:
                    table_info["query_alias_settings"] = copy.deepcopy(rt_alias_mappings[obj.result_table_id])

                if table_info["source_type"] == Scenario.LOG:
                    table_info["origin_table_id"] = obj.result_table_id
                    collector_config = CollectorConfig.objects.filter(table_id=obj.result_table_id).first()
                    # 为纳秒字段新增别名
                    if collector_config and collector_config.is_nanos and alias_settings_resolved:
                        table_info.setdefault("query_alias_settings", []).append(
                            {"field_name": "dtEventTimeStampNanos", "query_alias": "dtEventTimeStamp"}
                        )
                    # 轻量化聚类默认回写原表时，普通检索同样通过 signature 查询 BKBase 写入的字段。
                    if alias_settings_resolved and cls._writes_signature_to_source(index_set.index_set_id):
                        table_info.setdefault("query_alias_settings", []).append(
                            {"field_name": QUIX_SIGNATURE_FIELD, "query_alias": SIGNATURE_FIELD}
                        )
            table_info_list.append(table_info)

            # 纳秒采集新旧链路迁移路由补充
            nano_migrate_map = {}
            from apps.feature_toggle.models import FeatureToggle

            if FeatureToggle.objects.filter(name="nano_migrate_list").exists():
                nano_migrate_map = FeatureToggle.objects.filter(name="nano_migrate_list")[0].feature_config.get(
                    "nano_migrate_map", {}
                )
            if obj.result_table_id in nano_migrate_map:
                old_nano_table_info = copy.deepcopy(table_info)
                old_nano_table_info.update(
                    {
                        "table_id": cls.get_rt_id(effective_index_set_id, nano_migrate_map[obj.result_table_id]),
                        "index_set": nano_migrate_map[obj.result_table_id].replace(".", "_"),
                        "origin_table_id": nano_migrate_map[obj.result_table_id],
                    }
                )
                table_info_list.append(old_nano_table_info)
        return table_info_list

    @classmethod
    def enumerate_grep_route_tables(cls, index_set: LogIndexSet, is_analysis: bool) -> list[str]:
        """枚举 Grep 实际路由下的目标表，返回 ``table_id`` 列表。"""
        table_ids = []
        if index_set.is_group:
            children = LogIndexSet.objects.filter(index_set_id__in=index_set.get_child_index_set_ids())
            for child in children:
                table_infos = cls.get_index_set_table_info_list(
                    index_set=child,
                    is_analysis=is_analysis,
                    parent_index_set=index_set,
                    for_field_enum=True,
                )
                table_ids.extend(table_info["table_id"] for table_info in table_infos)
        else:
            table_infos = cls.get_index_set_table_info_list(
                index_set=index_set,
                is_analysis=is_analysis,
                for_field_enum=True,
            )
            table_ids.extend(table_info["table_id"] for table_info in table_infos)
        return table_ids

    @staticmethod
    def _writes_signature_to_source(index_set_id) -> bool:
        from apps.log_clustering.models import LogClusteringRuntime

        runtime = LogClusteringRuntime.objects.filter(index_set_id=index_set_id).first()
        config = (runtime.active_config or runtime.pending_config or {}) if runtime else {}
        return bool(config) and config.get("result_mode", "update_original") == "update_original"

    @staticmethod
    def _log_all_tables_skipped(index_set: LogIndexSet, skipped_tables: list[dict]) -> None:
        """全部结果表因存储集群失效被跳过时记录错误日志并保留已有路由。"""
        logger.error(
            "all result tables skipped due to unavailable storage clusters, keep existing router: "
            "index_group_id=%s, index_set_id=%s, result_table_ids=%s, storage_cluster_ids=%s, "
            "action=keep_existing_router",
            index_set.index_set_id if index_set.is_group else None,
            index_set.index_set_id,
            [item["result_table_id"] for item in skipped_tables],
            [item["storage_cluster_id"] for item in skipped_tables],
        )

    @classmethod
    def sync_router(
        cls,
        index_sets: LogIndexSet | list[LogIndexSet],
        raise_exception: bool = False,
        *,
        alias_mappings_by_id: dict[int, dict[str, list]] | None = None,
    ):
        """创建结果表路由信息。

        平台级索引集的跨空间数据隔离完全靠这里下发的 query_router_config 生效，静默失败会让
        可见范围和 IAM 入口先开放、过滤却没落地，形成越权窗口，所以这类索引集失败即抛出，
        由调用方连同配置一起回滚。普通索引集维持原有「记日志并继续」的行为，
        raise_exception 为 True 时同样失败即抛，供需要重试的调用方使用。
        存储集群解析失败时，普通索引集按单个失效子表跳过并继续同步其余表；
        全部子表因集群失效被跳过时保留已有路由；平台级索引集与
        ``raise_exception=True`` 仍按失败抛出。
        """
        if not isinstance(index_sets, list):
            index_sets = [index_sets]

        # data_label -> index_set，用于把并发写入的失败归因回具体索引集
        routed_index_sets = {}
        failed_platform_index_set_ids = set()
        affected_snapshot_index_set_ids = set()
        multi_execute_func = MultiExecuteFunc()
        for index_set in index_sets:
            try:
                affected_snapshot_index_set_ids.add(index_set.index_set_id)
                strict_invalid_storage = index_set.is_platform_index or raise_exception
                if not index_set.is_group:
                    affected_snapshot_index_set_ids.update(index_set.get_parent_index_set_ids())
                base_data_label = cls.get_data_label(index_set.index_set_id)
                analysis_data_label = f"{base_data_label}_analysis"
                # 统一处理普通路由和图表分析路由
                data_label_list = [base_data_label, analysis_data_label]
                # 保存别名时复用校验过的映射，避免二次查询失败导致下发内容与校验结果不一致。
                rt_alias_mappings = (alias_mappings_by_id or {}).get(index_set.index_set_id)
                if index_set.query_alias_settings and rt_alias_mappings is None:
                    try:
                        rt_alias_mappings, _ = IndexSetHandler.get_rt_alias_settings(
                            index_set.index_set_id, index_set.query_alias_settings
                        )
                    except Exception as e:
                        # 已配置别名但解析失败时，不要把 None 当作全量解析成功。
                        # 空映射会让所有 RT 省略 query_alias_settings，避免覆盖已有别名。
                        rt_alias_mappings = {}
                        logger.warning(
                            "get rt alias settings for index set(%s) failed: %s, "
                            "skip alias settings for all result tables",
                            index_set.index_set_id,
                            e,
                        )

                default_has_tables = False
                analysis_has_tables = False
                default_skipped_invalid_tables = []
                analysis_skipped_invalid_tables = []
                for data_label in data_label_list:
                    is_analysis = data_label == analysis_data_label
                    skipped_invalid_tables = []
                    # 获取索引列表
                    if index_set.is_group:
                        table_info_list = []
                        child_index_set_ids = index_set.get_child_index_set_ids()
                        child_index_sets = LogIndexSet.objects.filter(index_set_id__in=child_index_set_ids)
                        for child_index_set in child_index_sets:
                            table_infos = cls.get_index_set_table_info_list(
                                index_set=child_index_set,
                                is_analysis=is_analysis,
                                parent_index_set=index_set,
                                rt_alias_mappings=rt_alias_mappings,
                                raise_on_invalid_storage=strict_invalid_storage,
                                skipped_invalid_tables=skipped_invalid_tables,
                            )
                            table_info_list.extend(table_infos)
                    else:
                        table_info_list = cls.get_index_set_table_info_list(
                            index_set=index_set,
                            is_analysis=is_analysis,
                            rt_alias_mappings=rt_alias_mappings,
                            raise_on_invalid_storage=strict_invalid_storage,
                            skipped_invalid_tables=skipped_invalid_tables,
                        )
                    if is_analysis:
                        analysis_skipped_invalid_tables = skipped_invalid_tables
                    else:
                        default_skipped_invalid_tables = skipped_invalid_tables
                    # 如果有索引列表，则创建路由
                    if table_info_list:
                        if is_analysis:
                            analysis_has_tables = True
                        else:
                            default_has_tables = True
                        request_params = {
                            "data_label": data_label,
                            "space_id": index_set.space_uid.split("__")[-1],
                            "space_type": index_set.space_uid.split("__")[0],
                            "table_info": table_info_list,
                        }
                        cls._set_table_info_is_enabled(request_params)
                        multi_execute_func.append(
                            result_key=data_label,
                            func=TransferApi.bulk_create_or_update_log_router,
                            params=request_params,
                        )
                        routed_index_sets[data_label] = index_set
                # 因存储集群失效被跳过的表不触发路由清理，仅记录错误日志保留已有路由。
                skipped_tables = default_skipped_invalid_tables + analysis_skipped_invalid_tables
                if not default_has_tables and not analysis_has_tables and skipped_tables:
                    cls._log_all_tables_skipped(index_set, skipped_tables)
                elif not default_has_tables and analysis_has_tables and default_skipped_invalid_tables:
                    cls._log_all_tables_skipped(index_set, default_skipped_invalid_tables)
                elif default_has_tables and not analysis_has_tables and analysis_skipped_invalid_tables:
                    cls._log_all_tables_skipped(index_set, analysis_skipped_invalid_tables)
                else:
                    # 索引组的聚类路由由告警清理流程接管。
                    if index_set.is_group:
                        empty_labels = [
                            label
                            for label, present in (
                                (base_data_label, default_has_tables),
                                (analysis_data_label, analysis_has_tables),
                            )
                            if not present
                        ]
                        if empty_labels:
                            cls.schedule_clean_router(index_set, data_label_list=empty_labels)
                    elif not default_has_tables and not analysis_has_tables:
                        cls.schedule_clean_router(index_set)
                    elif not default_has_tables:
                        cls.schedule_clean_router(
                            index_set,
                            data_label_list=[
                                label
                                for label in cls.get_clean_data_labels(index_set.index_set_id)
                                if label != analysis_data_label
                            ],
                        )
            except Exception as e:
                logger.exception("create or update index set(%s) router failed：%s", index_set.index_set_id, e)
                if index_set.is_platform_index or raise_exception:
                    failed_platform_index_set_ids.add(index_set.index_set_id)

        # BKCI 等空间也会刷新关联 BKCC 的整份快照。父组即使 space_uid 不同也可能写同一份路由。
        spaces = {item.space_uid for item in routed_index_sets.values()}
        if len(spaces) < len(routed_index_sets) or any(item.is_group for item in routed_index_sets.values()):
            multi_execute_func.max_workers = 1

        # MultiExecuteFunc 默认会把 worker 异常直接吞掉，必须显式取回才能判断路由是否真的落库
        bkdata_ids = set()
        for data_label, result in multi_execute_func.run(return_exception=True).items():
            if not isinstance(result, Exception):
                item = routed_index_sets.get(data_label)
                if item and item.scenario_id == Scenario.BKDATA and data_label == cls.get_data_label(item.index_set_id):
                    bkdata_ids.add(item.index_set_id)
                continue
            logger.error("create or update log router(%s) failed：%s", data_label, result)
            failed_index_set = routed_index_sets.get(data_label)
            if failed_index_set is not None and (failed_index_set.is_platform_index or raise_exception):
                failed_platform_index_set_ids.add(failed_index_set.index_set_id)

        # 路由重建后目标表集合可能变化，清空本次处理索引集及其归属索引组的旧路由字段快照。
        if affected_snapshot_index_set_ids:
            LogIndexSet.invalidate_grep_route_fields_snapshots(affected_snapshot_index_set_ids)

        # 先完成普通路由写入。已提交的成员移除即使写入失败也要刷新聚类路由，事务回滚则取消投递。
        group_ids = [item.index_set_id for item in index_sets if item.is_group]
        if group_ids:
            schedule_group_clustering_route_sync(group_ids)

        if failed_platform_index_set_ids:
            raise PlatformIndexRouterSyncException(
                PlatformIndexRouterSyncException.MESSAGE.format(
                    index_set_ids=",".join(str(index_set_id) for index_set_id in sorted(failed_platform_index_set_ids))
                )
            )

        # 仅对准备过接管且源路由已成功同步的入口联动修复，空索引集仍由清理分支处理。
        if bkdata_ids:
            from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
            from apps.log_clustering.models import ClusteringConfig

            for index_set_id in ClusteringConfig.objects.filter(
                index_set_id__in=bkdata_ids, options__bkdata_legacy_route__isnull=False
            ).values_list("index_set_id", flat=True):
                DataFlowHandler.sync_clustered_route(index_set_id, raise_exception=raise_exception)

    def pre_update(self):
        if self.is_trace_log:
            self.is_trace_log_pre_check()

    def update(self, *, preserve_active=False):
        if self.category_id:
            self.index_set_obj.category_id = self.category_id

        storage_changed = self.index_set_obj.storage_cluster_id != self.storage_cluster_id
        old_storage_cluster_id = self.index_set_obj.storage_cluster_id if storage_changed else None

        self.index_set_obj.index_set_name = self.index_set_name
        self.index_set_obj.view_roles = self.view_roles
        self.index_set_obj.storage_cluster_id = self.storage_cluster_id
        self.index_set_obj.is_trace_log = self.is_trace_log

        # 对账只修复配置，不启用用户已经停用的索引集。
        need_sync_parent_router = not preserve_active and not self.index_set_obj.is_active
        if not preserve_active:
            self.index_set_obj.is_active = True

        # 时间字段更新
        self.index_set_obj.time_field = self.time_field
        self.index_set_obj.time_field_type = self.time_field_type
        self.index_set_obj.time_field_unit = self.time_field_unit

        # 上下文、实时日志 定位字段 排序字段更新
        if self.target_fields_raw is not None:
            self.index_set_obj.target_fields = self.target_fields_raw
        if self.sort_fields_raw is not None:
            self.index_set_obj.sort_fields = self.sort_fields_raw

        # 标签
        if self.bcs_cluster_id:
            tag_id = IndexSetTag.get_tag_id(name=self.bcs_cluster_id, space_uid=self.space_uid)
            tag_ids = list(self.index_set_obj.tag_ids)
            if str(tag_id) not in tag_ids:
                tag_ids.append(str(tag_id))
                self.index_set_obj.tag_ids = tag_ids

        # 平台级索引集
        was_platform_index = self.index_set_obj.is_platform_index
        if self.is_platform_index is not None:
            self.index_set_obj.is_platform_index = self.is_platform_index
            self.index_set_obj.platform_index_visibility = (
                self.platform_index_visibility if self.is_platform_index else None
            )
            self.index_set_obj.platform_index_filter = self.platform_index_filter if self.is_platform_index else None

        self.index_set_obj.save()

        if old_storage_cluster_id:
            # 保存旧的存储集群记录
            StorageClusterRecord.objects.create(
                index_set_id=self.index_set_obj.index_set_id, storage_cluster_id=old_storage_cluster_id
            )

        # 需移除的索引
        to_delete_indexes = [
            index
            for index in self.index_set_obj.indexes
            if index["result_table_id"] not in [index["result_table_id"] for index in self.indexes]
        ]

        for index in to_delete_indexes:
            IndexSetHandler(index_set_id=self.index_set_obj.index_set_id).delete_index(
                index["bk_biz_id"], index.get("time_field"), index["result_table_id"]
            )

        # 需更新的索引
        existing_rt_ids = {item["result_table_id"] for item in self.index_set_obj.indexes}
        to_update_indexes = [index for index in self.indexes if index.get("result_table_id") in existing_rt_ids]
        for index in to_update_indexes:
            update_params = {}
            if _scenario_id := index.get("scenario_id"):
                update_params.update({"scenario_id": _scenario_id})
            # 索引级别的 storage_cluster_id 优先，若无则在集群变更时使用索引集级别的 storage_cluster_id
            _storage_cluster_id = index.get("storage_cluster_id") or (
                self.storage_cluster_id if old_storage_cluster_id else None
            )
            if _storage_cluster_id:
                update_params.update({"storage_cluster_id": _storage_cluster_id})
            if _time_field_type := index.get("time_field_type"):
                update_params.update({"time_field_type": _time_field_type})
            if _time_field_unit := index.get("time_field_unit"):
                update_params.update({"time_field_unit": _time_field_unit})
            IndexSetHandler(index_set_id=self.index_set_obj.index_set_id).update_index(
                index["bk_biz_id"], index["result_table_id"], update_params
            )
            # 如果是采集项更新了存储集群，同步更新引用了这个采集项的索引集
            if self.index_set_obj.collector_config_id and _storage_cluster_id:
                LogIndexSetData.objects.filter(result_table_id=index["result_table_id"]).update(
                    storage_cluster_id=update_params["storage_cluster_id"]
                )

        # 需新增的索引
        to_append_indexes = [
            index
            for index in self.indexes
            if index["result_table_id"] not in [index["result_table_id"] for index in self.index_set_obj.indexes]
        ]
        for index in to_append_indexes:
            _scenario_id = index.get("scenario_id") or self.scenario_id
            _storage_cluster_id = index.get("storage_cluster_id") or self.storage_cluster_id
            IndexSetHandler(index_set_id=self.index_set_obj.index_set_id).add_index(
                bk_biz_id=index["bk_biz_id"],
                time_field=index.get("time_field") or self.time_field,
                result_table_id=index["result_table_id"],
                scenario_id=_scenario_id,
                storage_cluster_id=_storage_cluster_id,
                time_field_type=index.get("time_field_type") or self.time_field_type,
                time_field_unit=index.get("time_field_unit") or self.time_field_unit,
            )

        from apps.log_databus.handlers.collector.base import CollectorHandler

        self.parent_index_set_ids = CollectorHandler.obtain_parent_index_set_ids(
            self.parent_index_set_ids, self.parent_index_set_names, space_uid=self.space_uid, is_update=True
        )

        # 更新归属索引集
        IndexSetHandler(index_set_id=self.index_set_obj.index_set_id).update_parent_index_sets(
            self.parent_index_set_ids
        )

        # 更新归属索引集的路由
        if need_sync_parent_router:
            parent_index_set_ids = self.index_set_obj.get_parent_index_set_ids()
            parent_index_sets = LogIndexSet.objects.filter(index_set_id__in=parent_index_set_ids)
            self.sync_router(list(parent_index_sets))
        elif was_platform_index != self.index_set_obj.is_platform_index or (
            self.scenario_id == Scenario.LOG and storage_changed
        ):
            schedule_group_clustering_route_sync(self.index_set_obj.get_parent_index_set_ids())

        # 更新字段快照
        self._schedule_index_sync(sync_single_index_set_mapping_snapshot, self.index_set_obj.index_set_id)

        # 更新索引集归档配置
        self._schedule_index_sync(sync_index_set_archive, self.index_set_obj.index_set_id)

        return self.index_set_obj

    def post_update(self, index_set):
        self.post_create(index_set)
        return index_set

    def pre_delete(self):
        pass

    def delete(self):
        """软删除索引集与其结果表明细、清理存储集群切换记录，并解除父组关联。"""
        # 包裹在事务内，保证独立调用 delete() 时父组路由重算回调也一定在子索引集删除提交之后触发
        with transaction.atomic():
            parent_index_set_ids = self.index_set_obj.get_parent_index_set_ids()
            if parent_index_set_ids:
                IndexSetHandler(self.index_set_obj.index_set_id).remove_from_parent_index_sets(parent_index_set_ids)

            self.index_set_obj.delete()
            deleted_at = self.index_set_obj.deleted_at

            # 仅软删除索引集自身的结果表明细；与索引集共用 deleted_at 标识本次级联删除批次，
            # 供归档按“删除前仍有效的结果表集合”取数。
            LogIndexSetData.objects.filter(
                index_set_id=self.index_set_obj.index_set_id,
                type=IndexSetDataType.RESULT_TABLE.value,
            ).update(
                is_deleted=True,
                deleted_by=get_request_username(),
                deleted_at=deleted_at,
            )
            StorageClusterRecord.objects.filter(index_set_id=self.index_set_obj.index_set_id).delete()

    @classmethod
    def schedule_sync_router_by_ids(cls, index_set_ids: list[int]) -> None:
        """在事务提交后按最终成员同步父索引组路由，避免事务回滚前提前软删有效路由。"""
        unique_ids = list(dict.fromkeys(index_set_ids))
        if not unique_ids:
            return

        def _sync_after_commit():
            parent_index_sets = list(LogIndexSet.objects.filter(index_set_id__in=unique_ids, is_group=True))
            if parent_index_sets:
                cls.sync_router(parent_index_sets)

        transaction.on_commit(_sync_after_commit)

    @classmethod
    def get_clean_data_labels(cls, index_set_id: int) -> list[str]:
        """返回索引集/索引组需要联动清理的全部日志路由 data_label（默认、分析、聚类、Pattern）。"""
        from apps.log_clustering.handlers.quix.adapter import bkdata_pattern_label
        from apps.log_clustering.models import ClusteringConfig

        base_data_label = cls.get_data_label(index_set_id)
        labels = [
            base_data_label,
            f"{base_data_label}_analysis",
            f"{base_data_label}_clustered",
            f"{base_data_label}_pattern",
        ]
        if ClusteringConfig.objects.filter(
            index_set_id=index_set_id, options__bkdata_legacy_route__isnull=False
        ).exists():
            labels.append(bkdata_pattern_label(index_set_id))
        return labels

    @staticmethod
    def _extract_router_space(index_set: LogIndexSet) -> tuple[str, str]:
        space_uid = getattr(index_set, "space_uid", "") or ""
        if "__" in space_uid:
            space_type, space_id = space_uid.split("__", 1)
            if space_type and space_id:
                return space_type, space_id
        return "", ""

    @classmethod
    def _clean_router_by_params(
        cls,
        *,
        index_set_id: int,
        space_type: str,
        space_id: str,
        data_label_list: list[str],
    ) -> None:
        # 串行清理同一空间的多个 data_label，避免并发整份重写 space_to_result_table 时旧快照覆盖新结果
        for data_label in dict.fromkeys(data_label_list):
            if not data_label:
                continue
            try:
                TransferApi.clean_log_router(
                    {
                        "data_label": data_label,
                        "space_type": space_type,
                        "space_id": space_id,
                    }
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.exception("clean index set(%s) router(%s) failed: %s", index_set_id, data_label, e)

    @classmethod
    def schedule_clean_router(cls, index_set: LogIndexSet, data_label_list: list[str] | None = None) -> None:
        """在数据库事务提交后清理 Metadata 日志查询路由，防止外层事务回滚导致有效路由丢失。"""
        if not index_set:
            return

        space_type, space_id = cls._extract_router_space(index_set)
        if not (space_type and space_id):
            logger.warning(
                "clean index set(%s) router skipped: invalid space_uid(%s)",
                index_set.index_set_id,
                getattr(index_set, "space_uid", ""),
            )
            return

        index_set_id = index_set.index_set_id
        labels = list(data_label_list) if data_label_list is not None else cls.get_clean_data_labels(index_set_id)
        transaction.on_commit(
            lambda: cls._clean_router_by_params(
                index_set_id=index_set_id,
                space_type=space_type,
                space_id=space_id,
                data_label_list=labels,
            )
        )

    def post_delete(self, index_set):
        # 事务提交后清理 Metadata 日志查询路由，避免事务回滚丢失有效路由，也避免脏路由影响检索与导出
        self.schedule_clean_router(index_set)
        # @TODO 调用auth模块删除权限

    def is_trace_log_pre_check(self):
        if self.is_trace_log:
            rt_list = [index.get("result_table_id", "") for index in self.indexes]
            mapping_list: list = BkLogApi.mapping(
                {
                    "indices": ",".join(rt_list),
                    "scenario_id": self.scenario_id,
                    "storage_cluster_id": self.storage_cluster_id,
                    "bkdata_authentication_method": "user",
                }
            )
            property_dict: dict = MappingHandlers.find_property_dict(mapping_list)
            field_list: list = MappingHandlers.get_all_index_fields_by_mapping(property_dict)
            trace_proto_type = Proto.judge_trace_type(field_list)
            if trace_proto_type is not None:
                return True
            raise IndexTraceNotAcceptException()
        return False


class BkDataIndexSetHandler(BaseIndexSetHandler):
    scenario_id = Scenario.BKDATA

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 是否需要跳转到数据平台进行授权
        self.need_authorize = False

    def pre_create(self):
        super().pre_create()
        self.auto_authorize_rt()

    def pre_update(self):
        super().pre_update()
        self.auto_authorize_rt()

    def auto_authorize_rt(self):
        """
        自动授权
        """
        BkDataAuthHandler.authorize_result_table_to_token(
            result_tables=[index["result_table_id"] for index in self.indexes]
        )

    def check_rt_authorization_for_user(self):
        """
        判断用户是否拥有所有RT的管理权限
        """
        unauthorized_result_tables = BkDataAuthHandler(username=self.username).filter_unauthorized_rt_by_user(
            result_tables=[index["result_table_id"] for index in self.indexes]
        )
        if unauthorized_result_tables:
            raise UnauthorizedResultTableException(
                UnauthorizedResultTableException.MESSAGE.format(result_tables=",".join(unauthorized_result_tables))
            )

    def check_rt_authorization_for_token(self, index_set):
        result_tables = [index["result_table_id"] for index in self.indexes]
        unauthorized_result_tables = BkDataAuthHandler().filter_unauthorized_rt_by_token(result_tables=result_tables)

        LogIndexSetData.objects.filter(index_set_id=index_set.index_set_id).exclude(
            apply_status=LogIndexSetData.Status.ABNORMAL
        ).update(apply_status=LogIndexSetData.Status.NORMAL)

        if unauthorized_result_tables:
            # 如果存在没有权限的RT，要把状态设置为审批中
            LogIndexSetData.objects.filter(
                index_set_id=index_set.index_set_id,
                result_table_id__in=unauthorized_result_tables,
            ).update(apply_status=LogIndexSetData.Status.PENDING)

    def post_create(self, index_set):
        super().post_create(index_set)
        self.check_rt_authorization_for_token(index_set)


class EsIndexSetHandler(BaseIndexSetHandler):
    scenario_id = Scenario.ES


class LogIndexSetHandler(BaseIndexSetHandler):
    scenario_id = Scenario.LOG


class LogIndexSetDataHandler:
    def __init__(
        self,
        index_set_data,
        bk_biz_id,
        time_field,
        result_table_id,
        result_table_name=None,
        storage_cluster_id=None,
        scenario_id=None,
        time_field_type=None,
        time_field_unit=None,
        apply_status=LogIndexSetData.Status.NORMAL,
        bk_username=None,
    ):
        self.index_set_data = index_set_data
        self.bk_biz_id = bk_biz_id
        self.time_field = time_field
        self.result_table_id = result_table_id
        self.result_table_name = result_table_name
        self.storage_cluster_id = storage_cluster_id
        self.scenario_id = scenario_id
        self.time_field_type = time_field_type
        self.time_field_unit = time_field_unit
        self.apply_status = apply_status
        self.bk_username = get_request_username() or bk_username

    def add_index(self):
        """
        往索引集添加索引
        """
        obj, created = LogIndexSetData.objects.get_or_create(  # pylint: disable=unused-variable
            defaults={
                "time_field": self.time_field,
                "result_table_name": self.result_table_name,
                "apply_status": self.apply_status,
                "scenario_id": self.scenario_id,
                "storage_cluster_id": self.storage_cluster_id,
                "time_field_type": self.time_field_type,
                "time_field_unit": self.time_field_unit,
            },
            index_set_id=self.index_set_data.index_set_id,
            bk_biz_id=self.bk_biz_id or None,
            result_table_id=self.result_table_id,
            is_deleted=False,
        )
        LogIndexSet.invalidate_grep_route_fields_snapshots(
            [self.index_set_data.index_set_id, *self.index_set_data.get_parent_index_set_ids()]
        )
        return obj

    def delete_index(self):
        """
        删除索引
        """
        LogIndexSetData.objects.filter(
            index_set_id=self.index_set_data.index_set_id,
            result_table_id=self.result_table_id,
            bk_biz_id=self.bk_biz_id,
        ).delete()
        LogIndexSet.invalidate_grep_route_fields_snapshots(
            [self.index_set_data.index_set_id, *self.index_set_data.get_parent_index_set_ids()]
        )


class IndexSetFieldsConfigHandler:
    """索引集配置字段(展示字段以及排序字段)"""

    data: IndexSetFieldsConfig | None = None

    def __init__(
        self,
        config_id: int = None,
        index_set_id: int = None,
        scope: str = SearchScopeEnum.DEFAULT.value,
        index_set_ids: list = None,
        index_set_type: str = IndexSetType.SINGLE.value,
    ):
        self.config_id = config_id
        self.index_set_id = index_set_id
        self.scope = scope
        self.source_app_code = get_request_app_code()
        self.index_set_ids = index_set_ids
        self.index_set_type = index_set_type
        if config_id:
            try:
                self.data = IndexSetFieldsConfig.objects.get(pk=config_id)
            except IndexSetFieldsConfig.DoesNotExist:
                raise IndexSetFieldsConfigNotExistException()
        self.index_set_ids_hash = IndexSetFieldsConfig.get_index_set_ids_hash(self.index_set_ids)

    def retrieve(self) -> dict:
        if not self.data:
            raise IndexSetFieldsConfigNotExistException()
        return model_to_dict(self.data)

    def list(self, scope: str = SearchScopeEnum.DEFAULT.value) -> list:
        query_params = {"scope": scope, "source_app_code": self.source_app_code, "index_set_type": self.index_set_type}
        if self.index_set_type == IndexSetType.UNION.value:
            query_params.update({"index_set_ids_hash": self.index_set_ids_hash})
        else:
            query_params.update({"index_set_id": self.index_set_id})
        objs = IndexSetFieldsConfig.objects.filter(**query_params).all()
        config_list = [model_to_dict(obj) for obj in objs]
        config_list.sort(key=lambda c: c["name"] == DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME, reverse=True)
        return config_list

    def create_or_update(self, name: str, display_fields: list, sort_list: list):
        username = get_request_external_username() or get_request_username()
        # 校验配置需要修改名称时, 名称是否可用
        if self.data and self.data.name != name or not self.data:
            if self.index_set_type == IndexSetType.UNION.value:
                if IndexSetFieldsConfig.objects.filter(
                    name=name, index_set_ids_hash=self.index_set_ids_hash, source_app_code=self.source_app_code
                ).exists():
                    raise IndexSetFieldsConfigAlreadyExistException()
            else:
                if IndexSetFieldsConfig.objects.filter(
                    name=name, index_set_id=self.index_set_id, source_app_code=self.source_app_code
                ).exists():
                    raise IndexSetFieldsConfigAlreadyExistException()

        if self.data:
            # 更新配置, 只允许更新name, display_fields, sort_list
            if self.data.name != DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME:
                self.data.name = name
            self.data.display_fields = display_fields
            self.data.sort_list = sort_list
            self.data.is_customized = True
            self.data.save()
        else:
            # 创建配置
            params = {
                "name": name,
                "display_fields": display_fields,
                "sort_list": sort_list,
                "scope": self.scope,
                "source_app_code": self.source_app_code,
            }
            if self.index_set_type == IndexSetType.UNION.value:
                params.update(
                    {
                        "index_set_ids": self.index_set_ids,
                        "index_set_ids_hash": self.index_set_ids_hash,
                        "index_set_type": IndexSetType.UNION.value,
                    }
                )
            else:
                params.update({"index_set_id": self.index_set_id, "index_set_type": IndexSetType.SINGLE.value})
            self.data = IndexSetFieldsConfig.objects.create(is_customized=True, **params)
            self.data.created_by = username
            self.data.save()

        if self.index_set_type == IndexSetType.UNION.value:
            return model_to_dict(self.data)
        # add user_operation_record
        try:
            log_index_set_obj = LogIndexSet.objects.get(index_set_id=self.index_set_id)
            operation_record = {
                "username": username,
                "biz_id": 0,
                "space_uid": log_index_set_obj.space_uid,
                "record_type": UserOperationTypeEnum.INDEX_SET_CONFIG,
                "record_sub_type": log_index_set_obj.scenario_id,
                "record_object_id": self.index_set_id,
                "action": UserOperationActionEnum.UPDATE if self.data else UserOperationActionEnum.CREATE,
                "params": {
                    "index_set_id": self.index_set_id,
                    "display_fields": display_fields,
                    "sort_list": sort_list,
                    "source_app_code": self.source_app_code,
                },
            }
        except LogIndexSet.DoesNotExist:
            logger.exception(f"LogIndexSet --> {self.index_set_id} does not exist")
        else:
            user_operation_record.delay(operation_record)

        return model_to_dict(self.data)

    def delete(self):
        IndexSetFieldsConfig.delete_config(self.config_id)


class UserIndexSetConfigHandler:
    # 检索页修改列宽、排序时会原样回传整份配置，用响应中的快照区分继承和个人选择。
    INHERITED_FILTERS = "_inheritedFilterFields"
    FILTER_KEYS = {"filterSetting", "fixedFilterAddition", "filterAddition"}
    TABLE_DEFAULTS = {"sortList": [], "displayFields": [], "fieldsWidth": {}}

    def _table_snapshot(self, config):
        return {key: copy.deepcopy(config[key]) for key in self.TABLE_DEFAULTS if key in config}

    def __init__(
        self,
        index_set_id: int = None,
        index_set_ids: list[int] = None,
        index_set_type: str = IndexSetType.SINGLE.value,
    ):
        self.index_set_id = index_set_id
        self.index_set_ids = index_set_ids
        self.index_set_type = index_set_type
        # 对列表进行排序
        if self.index_set_ids:
            self.index_set_ids.sort()

    @staticmethod
    def _has_personal_filters(config: dict) -> bool:
        # 旧配置没有操作来源，已有空列表或关闭状态按用户主动选择处理。
        return "filterSetting" in config or "fixedFilterAddition" in config or bool(config.get("filterAddition"))

    def apply_default_filters(self, config: dict, custom_config: dict, fields: list[dict]) -> dict:
        """仅填充常驻控件，不写入个人配置，也不预设查询值。"""
        if not isinstance(config, dict) or not isinstance(custom_config, dict):
            return config
        names = custom_config.get("default_filter_fields")
        if not isinstance(names, list) or not names or not isinstance(fields, list):
            return config
        if self._has_personal_filters(config):
            return config

        candidates = filter_candidates(fields)
        selected = [name for name in names if isinstance(name, str) and name in candidates]
        if not selected:
            return config
        return {
            **config,
            "filterSetting": [candidates[name] for name in selected],
            "fixedFilterAddition": True,
            "filterAddition": [],
            self.INHERITED_FILTERS: {
                "index_set_id": self.index_set_id,
                "fields": selected,
                "table": self._table_snapshot(config),
            },
        }

    def _is_inherited(self, config: dict, marker: dict) -> bool:
        if config.get("fixedFilterAddition") is not True or config.get("filterAddition"):
            return False
        fields = config.get("filterSetting")
        if not isinstance(fields, list) or not fields or not all(isinstance(field, dict) for field in fields):
            return False
        names = [field.get("field_name") for field in fields]
        return marker.get("fields") == names

    @transaction.atomic
    def update_or_create(self, index_set_config: dict):
        """仅在回传未改变的继承快照时保留数据库里较新的个人筛选。"""
        single = self.index_set_type == IndexSetType.SINGLE.value
        ids = self.index_set_id if single else self.index_set_ids
        lookup = {
            "username": get_request_username(),
            "index_set_hash": UserIndexSetCustomConfig.get_index_set_hash(ids),
        }
        params = {"index_set_id": ids} if single else {"index_set_ids": ids}
        stored = index_set_config.copy()
        marker = stored.pop(self.INHERITED_FILTERS, None)
        if single and isinstance(marker, dict) and marker.get("index_set_id") == self.index_set_id:
            inherited = self._is_inherited(stored, marker)
            if inherited:
                for key in self.FILTER_KEYS:
                    stored.pop(key, None)
            obj, created = UserIndexSetCustomConfig.objects.select_for_update().get_or_create(
                **lookup, defaults={**params, "index_set_config": stored}
            )
            if not created:
                previous = obj.index_set_config if isinstance(obj.index_set_config, dict) else {}
                # 整份回传时，未改动的表格设置沿用锁内最新值。兼容没有 table 的旧标记。
                baseline = marker.get("table")
                if isinstance(baseline, dict):
                    # 首次加载没有个人记录，前端仍会补齐空数组和空列宽。
                    for key, empty in self.TABLE_DEFAULTS.items():
                        if key in stored and stored[key] == baseline.get(key, empty):
                            stored.pop(key)
                stored = {**previous, **stored}
                obj.index_set_config = stored
                obj.save(update_fields=["index_set_config"])
            if inherited and not self._has_personal_filters(stored):
                controls = {key: index_set_config[key] for key in self.FILTER_KEYS if key in index_set_config}
                marker = {**marker, "table": self._table_snapshot(stored)}
                index_set_config = {**stored, **controls, self.INHERITED_FILTERS: marker}
            else:
                index_set_config = {**stored, self.INHERITED_FILTERS: None}
        else:
            obj, _ = UserIndexSetCustomConfig.objects.update_or_create(
                **lookup, defaults={**params, "index_set_config": stored}
            )
            if self.INHERITED_FILTERS in index_set_config:
                index_set_config = {**stored, self.INHERITED_FILTERS: None}
        return {**model_to_dict(obj), "index_set_config": index_set_config}

    def get_index_set_config(self):
        """
        获取用户索引集配置
        """
        if self.index_set_type == IndexSetType.SINGLE.value:
            index_set_id = self.index_set_id
        elif self.index_set_type == IndexSetType.UNION.value:
            index_set_id = self.index_set_ids

        index_set_hash = UserIndexSetCustomConfig.get_index_set_hash(index_set_id)
        obj = UserIndexSetCustomConfig.objects.filter(
            index_set_hash=index_set_hash,
            username=get_request_username(),
        ).first()
        return obj.index_set_config if obj and isinstance(obj.index_set_config, dict) else {}


class IndexSetCustomConfigHandler:
    def __init__(
        self,
        index_set_id: int = None,
        index_set_ids: list[int] = None,
        index_set_type: str = IndexSetType.SINGLE.value,
    ):
        self.index_set_id = index_set_id
        self.index_set_ids = index_set_ids
        self.index_set_type = index_set_type
        # 对列表进行排序
        if self.index_set_ids:
            self.index_set_ids.sort()
        self.index_set_hash = self.get_index_set_hash()

    @transaction.atomic()
    def update_or_create(self, index_set_config: dict):
        """
        单索引集按配置项更新，避免日志分级和默认常驻筛选互相覆盖。
        :param index_set_config: 索引集自定义配置
        """
        if self.index_set_type == IndexSetType.SINGLE.value:
            obj, created = IndexSetCustomConfig.objects.select_for_update().get_or_create(
                index_set_hash=self.index_set_hash,
                defaults={"index_set_id": self.index_set_id, "index_set_config": index_set_config},
            )
            if not created:
                previous = obj.index_set_config if isinstance(obj.index_set_config, dict) else {}
                obj.index_set_config = {**previous, **index_set_config}
                obj.save(update_fields=["index_set_config"])
        else:
            obj, _ = IndexSetCustomConfig.objects.update_or_create(
                index_set_hash=self.index_set_hash,
                defaults={"index_set_ids": self.index_set_ids, "index_set_config": index_set_config},
            )
        return model_to_dict(obj)

    def get_index_set_hash(self):
        """
        获取索引集hash值
        """
        if self.index_set_type == IndexSetType.SINGLE.value:
            return IndexSetCustomConfig.get_index_set_hash(self.index_set_id)
        elif self.index_set_type == IndexSetType.UNION.value:
            return IndexSetCustomConfig.get_index_set_hash(self.index_set_ids)

    def get_index_set_config(self):
        """
        获取索引集自定义配置
        """
        obj = IndexSetCustomConfig.objects.filter(
            index_set_hash=self.index_set_hash,
        ).first()
        return obj.index_set_config if obj and isinstance(obj.index_set_config, dict) else {}
