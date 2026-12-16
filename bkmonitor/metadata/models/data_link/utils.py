"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import hashlib
import json
import logging
import re
import secrets
import string
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import IntegrityError, transaction
from jinja2.sandbox import SandboxedEnvironment as Environment
from pypinyin import lazy_pinyin
from tenacity import retry, stop_after_attempt, wait_exponential

from core.drf_resource import api
from metadata import models
from metadata.config import DATABASE_CONNECTION_NAME
from metadata.models.constants import DT_TIME_STAMP
from metadata.models.data_link.constants import MATCH_DATA_NAME_PATTERN, DataLinkNameScene

logger = logging.getLogger("metadata")

if TYPE_CHECKING:
    from metadata.models.data_source import DataSource

BKBASE_RESULT_TABLE_FIELD_TYPE_MAP = {
    # flattened 是 ES mapping 类型，BKBase V4 ResultTable 字段类型使用 string 表达。
    "flattened": "string",
}

RANDOM_NAME_STRATEGIES = {
    "bk_standard_v2_time_series": DataLinkNameScene.STANDARD_V2_TIME_SERIES,
    "uptimecheck_time_series": DataLinkNameScene.UPTIMECHECK,
    "bk_standard_time_series": DataLinkNameScene.STANDARD_PLUGIN,
    "bk_exporter_time_series": DataLinkNameScene.EXPORTER_PLUGIN,
    "graph_relation_time_series": DataLinkNameScene.GRAPH,
    "bcs_federal_proxy_time_series": DataLinkNameScene.FEDERAL_PROXY,
    "bcs_federal_subset_time_series": DataLinkNameScene.FEDERAL_SUBSET,
}


def generate_bkdata_resource_name(scene: DataLinkNameScene, source_id: int) -> str:
    """仅为首次创建生成候选名；已分配的身份必须从持久化关系读取。"""
    # 场景和数值 ID 用于辨识来源，随机串区分同一来源的不同资源；调用方负责保存和复用。
    # 限定场景码与 ID 范围，使最长名称也满足 BKBase 的 40 字符限制。
    if not isinstance(scene, DataLinkNameScene) or type(source_id) is not int or not 0 < source_id <= 2**63 - 1:
        raise ValueError(f"invalid resource name source: scene={scene!r}, source_id={source_id!r}")
    suffix = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(12))
    return f"bkm_{scene.value}_{source_id}_{suffix}"


def create_resource_with_random_name(
    model, scene: DataLinkNameScene, source_id: int, *, name_field="name", conflict_models=(), **fields
):
    """通过唯一约束分配名称；只重试确定的同名冲突，其他数据库异常原样抛出。"""
    manager = model.objects.using(DATABASE_CONNECTION_NAME)
    for _ in range(5):
        name = generate_bkdata_resource_name(scene, source_id)
        identity = {name_field: name}
        # DataLink 名称是全局主键，组件名称则在租户和 namespace 内唯一。
        if name_field != "data_link_name":
            identity.update(bk_tenant_id=fields["bk_tenant_id"], namespace=fields["namespace"])
        # 新建的 Binding/Databus 可能沿用 RT 候选名，需同时避开这些组件种类中已占用的名称。
        if manager.filter(**identity).exists() or any(
            other.objects.using(DATABASE_CONNECTION_NAME).filter(**identity).exists() for other in conflict_models
        ):
            continue
        try:
            with transaction.atomic(using=DATABASE_CONNECTION_NAME):
                return manager.create(**{name_field: name}, **fields)
        except IntegrityError:
            # 预查后仍可能被并发占名；只对该名称确实已存在的情况重试，其他约束错误原样抛出。
            if not manager.filter(**identity).exists():
                raise
    raise ValueError(f"unable to allocate resource name: {model.__name__}, scene={scene}, source_id={source_id}")


def clean_redundant_underscores(table_id: str) -> str:
    """
    清理连续的下划线，确保只保留单个下划线
    """
    while "__" in table_id:
        table_id = table_id.replace("__", "_")
    table_id = table_id.rstrip("_")
    return table_id


def compose_bkdata_table_id(table_id: str, strategy: str | None = None, max_length: int = 40) -> str:
    """
    获取计算平台结果表ID, 计算平台元数据长度限制为40，不可超出
    @param table_id: 监控平台结果表ID
    @param strategy: 链路策略
    @param max_length: 结果名长度上限，调用方需要拼接版本后缀时传入更小的值
    """
    # 按照 '__default__' 截断，取前半部分
    table_id = table_id.split(".__default__")[0]
    table_id = table_id.lower()

    # 转换中划线和点为下划线
    table_id = table_id.replace("-", "_").replace(".", "_")

    # 检测并处理中文字符，将其转换为拼音
    chinese_characters = "".join(char for char in table_id if "\u4e00" <= char <= "\u9fff")
    if chinese_characters:
        table_id = "".join("".join(lazy_pinyin(char)) if "\u4e00" <= char <= "\u9fff" else char for char in table_id)

    # 处理负数开头和其他特殊情况
    if table_id.startswith("_"):
        table_id = f"bkm_neg_{table_id.lstrip('_')}"
    else:
        table_id = f"bkm_{table_id}"

    # 计算哈希值, 采用 hash 方式确保 table_id 唯一
    hash_suffix = hashlib.md5(table_id.encode()).hexdigest()[:5]

    # 添加 `_fed` 后缀（如果 strategy 为 `bcs_federal_subset_time_series`）
    suffix = "_fed" if strategy == models.DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES else ""
    base_length = max(max_length - len(suffix) - 6, 1)  # 留出哈希值和下划线的长度

    # 如果长度超过限制，截断并添加哈希值和后缀
    if len(table_id) + len(suffix) > max_length:
        table_id = f"{table_id[:base_length]}_{hash_suffix}{suffix}"
    else:
        table_id = f"{table_id}{suffix}"

    table_id = clean_redundant_underscores(table_id)

    return table_id


def parse_and_get_rt_biz_id(table_id: str) -> int:
    """
    解析并获取监控平台结果表的业务ID信息
    @param table_id: 监控平台结果表ID
    @return: 业务ID
    """
    match = re.match(r"^(\d+)", table_id)
    if match:
        # 如果匹配成功，返回数字部分并转换为整数
        return int(match.group(1))
    else:
        return settings.DEFAULT_BKDATA_BIZ_ID


def compose_config(tpl: str, render_params: dict, err_msg_prefix: str | None = "compose config") -> dict[str, Any]:
    """渲染配置模板"""
    content = Environment().from_string(tpl).render(**render_params)
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        logger.error("%s parse data_id config error: %s", err_msg_prefix, e)
        return {}


def get_bkdata_data_id_name(data_name: str) -> str:
    # 剔除不符合的字符
    refine_data_name = re.sub(MATCH_DATA_NAME_PATTERN, "", data_name)
    # 截取长度为45的字符串，同时拼装前缀
    return f"bkm_{refine_data_name[-45:].lower()}"


def compose_bkdata_data_id_name(data_name: str, strategy: str | None = None) -> str:
    """
    组装bkdata数据源名称，支持中文处理
    @param data_name: 监控平台数据源名称
    @param strategy: 链路策略
    """
    # 先按原正则剔除特殊字符（包括中文）
    refine_data_name = re.sub(MATCH_DATA_NAME_PATTERN, "", data_name)

    # 针对剔除掉的中文字符进行处理
    chinese_characters = "".join(char for char in data_name if "\u4e00" <= char <= "\u9fff")
    if chinese_characters:
        chinese_pinyin = "".join(lazy_pinyin(chinese_characters))  # 转为全拼音
        refine_data_name += chinese_pinyin  # 拼接拼音到 refined_name

    # 去除空格
    refine_data_name = refine_data_name.replace(" ", "")

    # 将减号替换为下划线
    refine_data_name = refine_data_name.replace("-", "_")

    # 去除所有非字母、数字、下划线、减号字符
    refine_data_name = re.sub(r"[^a-zA-Z0-9_-]", "", refine_data_name)

    # 替换连续的下划线为单个下划线
    data_id_name = f"bkm_{re.sub(r'_+', '_', refine_data_name)}"

    # 控制长度
    if len(refine_data_name) > 45:
        # 截取长度为45的字符串
        truncated_name = refine_data_name[-39:].lower().strip("_")
        # 计算哈希值
        hash_suffix = hashlib.md5(refine_data_name.encode()).hexdigest()[:5]
        data_id_name = f"bkm_{truncated_name}_{hash_suffix}"

    # 拼装前缀和哈希值
    if strategy == models.DataLink.BCS_FEDERAL_SUBSET_TIME_SERIES:
        data_id_name = "fed_" + data_id_name

    return data_id_name


def find_registered_bkdata_data_id_name(data_source: "DataSource", namespace: str) -> str | None:
    """在租户和命名空间范围内按 Data ID 查找最近更新的已注册资源名。"""
    data_id_config = (
        models.DataIdConfig.objects.filter(
            bk_tenant_id=data_source.bk_tenant_id,
            namespace=namespace,
            bk_data_id=data_source.bk_data_id,
            event_type_override__isnull=True,
        )
        .exclude(name="")
        .only("name")
        .order_by("-last_modify_time", "-id")
        .first()
    )
    return data_id_config.name if data_id_config is not None else None


def get_registered_bkdata_data_id_name(
    data_source: "DataSource",
    namespace: str,
) -> str:
    """获取 DataLink 依赖的已注册 BKBase DataId 名称。

    DataLink 是 DataId 的调用方，不能在依赖缺失时自行生成名称继续执行。当前租户和
    命名空间下没有对应 ``DataIdConfig`` 时直接抛错，由上层中止链路配置流程。

    Args:
        data_source: 待接入 DataLink 的监控数据源。
        namespace: BKBase 资源命名空间。

    Returns:
        已注册且可供 DataBus source 引用的 DataId 名称。

    Raises:
        DataIdConfig.DoesNotExist: 当前作用域内没有该 ``bk_data_id`` 的注册记录。
    """
    data_id_name = find_registered_bkdata_data_id_name(data_source, namespace)
    if data_id_name:
        logger.info(
            "get_registered_bkdata_data_id_name: use DataIdConfig name, tenant->[%s], namespace->[%s], "
            "bk_data_id->[%s], name->[%s]",
            data_source.bk_tenant_id,
            namespace,
            data_source.bk_data_id,
            data_id_name,
        )
        return data_id_name

    raise models.DataIdConfig.DoesNotExist(
        "DataIdConfig not found, "
        f"bk_tenant_id={data_source.bk_tenant_id}, namespace={namespace}, bk_data_id={data_source.bk_data_id}"
    )


def compose_transfer_consumer_group(data_source: "DataSource") -> str:
    """按 transfer 规则生成消费组：配置前缀 + 数据源 Kafka topic。"""
    topic = data_source.mq_config.topic
    if not topic:
        logger.warning(
            "compose_transfer_consumer_group: data_source->[%s] mq topic is empty, not generate consumer group",
            data_source.bk_data_id,
        )
        return ""
    return f"{settings.TRANSFER_CONSUMER_GROUP_ID}{topic}"


def get_federal_vm_table_id(bk_tenant_id: str, namespace: str, table_id: str) -> str:
    """读取联邦目标的完整 VMRT；Subset 的 ConditionalSink 映射不是结果表。"""
    # BkBaseResultTable 不含 namespace，需要借助关联链路或实际 RT 判断映射的作用域。
    links = {
        link.pk: link
        for link in models.DataLink.objects.filter(
            data_link_name__in=models.BkBaseResultTable.objects.filter(
                bk_tenant_id=bk_tenant_id, monitor_table_id=table_id
            ).values("data_link_name")
        )
    }
    table_ids = set()
    for record in models.BkBaseResultTable.objects.filter(
        bk_tenant_id=bk_tenant_id, monitor_table_id=table_id, storage_type=models.ClusterInfo.TYPE_VM
    ).exclude(bkbase_table_id__in=["", None]):
        link = links.get(record.data_link_name)
        if link is not None:
            # Subset 的映射可能借用 ConditionalSink 名称，只接受普通或 Proxy 的真实 VMRT。
            if (link.bk_tenant_id, link.namespace) != (bk_tenant_id, namespace) or link.data_link_strategy not in {
                models.DataLink.BCS_FEDERAL_PROXY_TIME_SERIES,
                models.DataLink.BK_STANDARD_V2_TIME_SERIES,
            }:
                continue
        elif not models.ResultTableConfig.objects.filter(
            bk_tenant_id=bk_tenant_id, namespace=namespace, bkbase_table_id=record.bkbase_table_id
        ).exists():
            # 没有链路时，通过实际 RT 确认 namespace，避免拿到另一 namespace 的映射。
            continue
        if record.bkbase_table_id:
            table_ids.add(record.bkbase_table_id)
    configured_table_ids = table_ids.copy()
    # AccessVMRecord 可能同时保留旧清洗表和当前联邦输出表。
    table_ids.update(
        models.AccessVMRecord.objects.filter(bk_tenant_id=bk_tenant_id, result_table_id=table_id)
        .exclude(vm_result_table_id="")
        .values_list("vm_result_table_id", flat=True)
    )
    if len(table_ids) > 1:
        # 优先使用当前命名空间中实际存在的 RT；Binding 的归属与存储由调用方继续确认。
        component_table_ids = set(
            models.ResultTableConfig.objects.filter(
                bk_tenant_id=bk_tenant_id,
                namespace=namespace,
                bkbase_table_id__in=table_ids,
                data_type="metric",
            ).values_list("bkbase_table_id", flat=True)
        )
        if len(component_table_ids) == 1 and configured_table_ids <= component_table_ids:
            return component_table_ids.pop()
        raise ValueError(f"conflicting federation VMRTs: table={table_id}, vmrts={sorted(table_ids)}")
    return next(iter(table_ids), "")


def get_bkbase_raw_data_id_name(data_source, table_id, namespace=settings.DEFAULT_VM_DATA_LINK_NAMESPACE):
    """读取联邦 source 的真实身份，兼容 V3 独立申请的额外 DataId。"""
    record = models.AccessVMRecord.objects.filter(
        bk_tenant_id=data_source.bk_tenant_id,
        result_table_id=table_id,
    ).last()
    # 先确定实际消费的 DataId，再查它的登记名；V3 额外 DataId 与监控 DataId 不能互换。
    source_data_id = record.bk_base_data_id if record and record.bk_base_data_id > 0 else data_source.bk_data_id
    registered_names = set(
        models.DataIdConfig.objects.filter(
            bk_tenant_id=data_source.bk_tenant_id,
            namespace=namespace,
            bk_data_id=source_data_id,
            event_type_override__isnull=True,
        )
        .exclude(name="")
        .values_list("name", flat=True)
    )
    if len(registered_names) > 1:
        raise ValueError(f"ambiguous federation DataId names: data_id={source_data_id}")
    if registered_names:
        return registered_names.pop()
    # V3 额外 DataId 可能尚未镜像到本地；查询真实来源，失败时不能猜测另一个资源名。
    if record and record.bk_base_data_id > 0:
        raw_name = get_bkbase_raw_data_name_for_v3_datalink(data_source.bk_tenant_id, source_data_id)
        if raw_name:
            return raw_name
    raise models.DataIdConfig.DoesNotExist(
        f"federation DataId not found: tenant={data_source.bk_tenant_id}, namespace={namespace}, data_id={source_data_id}"
    )


@retry(stop=stop_after_attempt(4), wait=wait_exponential(multiplier=1, min=1, max=10))
def get_bkbase_raw_data_name_for_v3_datalink(bk_tenant_id: str, bkbase_data_id: int):
    """
    获取计算平台对应的data_id_name，适配V3迁移V4场景，具备重试能力
    @param bkbase_data_id: 计算平台数据源ID
    """
    try:
        raw_data_name = api.bkdata.get_bkbase_raw_data_with_data_id(
            bk_tenant_id=bk_tenant_id, bkbase_data_id=bkbase_data_id
        ).get("raw_data_name")
        return raw_data_name
    except Exception as e:  # pylint: disable=broad-except
        logger.info("get_bkbase_raw_data_name_for_v3_datalink: bkbase_data_id->[%s] error->[%s]", bkbase_data_id, e)
        raise e


def is_k8s_metric_data_id(data_name: str) -> bool:
    """判断是否为k8s指标数据源"""
    try:
        obj = models.DataSource.objects.get(data_name=data_name)
    except models.DataSource.DoesNotExist:
        raise ValueError(f"data_name {data_name} not exist")
    data_id = obj.bk_data_id

    return models.BCSClusterInfo.objects.filter(K8sMetricDataID=data_id).exists()


def get_data_source_related_info(bk_data_id):
    """
    获取数据源关联信息
    @param bk_data_id: 数据源ID
    @return: 数据源ID、数据源名称、结果表ID、VM结果表ID
    """
    logger.info("get_data_source_related_info: try to get data_source related info for bk_data_id->[%s]", bk_data_id)
    try:
        ds = models.DataSource.objects.get(bk_data_id=bk_data_id)
        table_id = (
            models.DataSourceResultTable.get_primary_relations(bk_tenant_id=ds.bk_tenant_id, bk_data_id=bk_data_id)
            .get()
            .table_id
        )
        vm_result_table_id = (
            models.AccessVMRecord.objects.filter(bk_tenant_id=ds.bk_tenant_id, result_table_id=table_id)
            .values_list("vm_result_table_id", flat=True)
            .first()
        )

        return {
            "bk_data_id": bk_data_id,
            "data_name": ds.data_name,
            "result_table_id": table_id,
            "vm_result_table_id": vm_result_table_id,
        }
    except Exception as e:  # pylint: disable=broad-except
        logger.error(
            "get_data_source_related_info: get data_source related info failed,bk_data_id->[%s] error->[%s]",
            bk_data_id,
            e,
        )
        return {}


def generate_result_table_field_list(table_id, bk_tenant_id, *, unique_field_list: Sequence[str] = ()):
    """
    生成结果表字段列表,供BkBase V4链路配置使用
    @param table_id: 监控平台结果表ID
    @param bk_tenant_id: 租户ID
    """
    # 查询指定table_id的所有字段数据
    fields_data = models.ResultTableField.objects.filter(table_id=table_id, bk_tenant_id=bk_tenant_id).values(
        "field_name", "description", "field_type", "tag"
    )

    field_list = []
    idx = 0  # 初始化 idx

    for field in fields_data:
        field_name = field["field_name"]
        field_alias = field["description"]
        if field_alias == "":
            field_alias = field_name
        field_type = BKBASE_RESULT_TABLE_FIELD_TYPE_MAP.get(field["field_type"], field["field_type"])
        tag = field["tag"]

        # BKBase 通常自动生成时间字段；ES 回写主键必须在结果表中显式声明。
        if field_name.lower() == DT_TIME_STAMP.lower() and field_name not in unique_field_list:
            continue

        # 如果tag不是 'dimension'，则 is_dimension 为 False
        is_dimension = tag == "dimension"

        # 创建字典并追加到列表中
        field_list.append(
            {
                "field_name": field_name,
                "field_alias": field_alias,
                "field_type": field_type,
                "is_dimension": is_dimension,
                "field_index": idx,
            }
        )

        idx += 1  # 每次循环完成后手动增加 idx

    return field_list
