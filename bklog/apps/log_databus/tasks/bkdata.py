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

from typing import Any

from blueapps.contrib.celery_tools.periodic import periodic_task
from celery.schedules import crontab

from apps.api import CCApi
from apps.api.modules.bkdata_access import BkDataAccessApi
from apps.api.modules.utils import get_non_bkcc_space_related_bkcc_biz_id
from apps.exceptions import ApiResultError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import (
    FEATURE_BKBASE_V4_DATA_SYNC,
    FEATURE_BKDATA_DATAID,
    SCENARIO_BKDATA,
)
from apps.log_clustering.exceptions import CreateBkdataDataIdException
from apps.log_databus.constants import (
    ADMIN_REQUEST_USER,
    BKDATA_DATA_REGION,
    BKDATA_DATA_SCENARIO,
    BKDATA_DATA_SCENARIO_ID,
    BKDATA_DATA_SENSITIVITY,
    BKDATA_DATA_SOURCE,
    BKDATA_DATA_SOURCE_TAGS,
    BKDATA_PERMISSION,
    BKDATA_TAGS,
    MAX_CREATE_BKDATA_DATA_ID_FAIL_COUNT,
    META_DATA_ENCODING,
)
from apps.log_databus.models import CollectorConfig
from apps.log_databus.utils.bkdata_clean import BKDataCleanUtils
from apps.log_search.models import Space
from apps.utils.function import ignored
from apps.utils.log import logger
from apps.utils.task import high_priority_task


@high_priority_task(ignore_result=True)
def async_create_bkdata_data_id(collector_config_id: int, platform_username: str = None):
    collector_config = CollectorConfig.objects.get(collector_config_id=collector_config_id)
    # 命中 V4 数据同步方式的业务不自动注册 V3 Data ID，聚类仍可直接调用同步函数按需注册。
    if FeatureToggleObject.switch(FEATURE_BKBASE_V4_DATA_SYNC, collector_config.get_bk_biz_id()):
        return
    create_bkdata_data_id(collector_config, platform_username)


def create_bkdata_data_id(collector_config: CollectorConfig, platform_username: str = None, raise_exception=False):
    # 对应开关未开启
    toggle_switch = FeatureToggleObject.switch(name=FEATURE_BKDATA_DATAID)
    if not toggle_switch:
        return

    if not collector_config.bk_data_id or collector_config.bkdata_data_id:
        return

    # 检验非CC业务的空间是否关联了CC业务, 如果不关联, 则跳过同步
    bk_biz_id = collector_config.get_bk_biz_id()
    if bk_biz_id < 0:
        related_bk_biz_id = get_non_bkcc_space_related_bkcc_biz_id(bk_biz_id)
        if related_bk_biz_id < 0:
            return
        bk_biz_id = related_bk_biz_id
    bk_tenant_id = Space.get_tenant_id(bk_biz_id=bk_biz_id)

    try:
        BkDataAccessApi.get_deploy_summary(
            {"raw_data_id": collector_config.bk_data_id, "bk_biz_id": bk_biz_id},
            bk_tenant_id=bk_tenant_id,
        )
        # 如果获取 data_id 没有报错，说明已经在计算平台注册过，直接赋值保存即可
        collector_config.bkdata_data_id = collector_config.bk_data_id
        collector_config.save(update_fields=["bkdata_data_id"])

        logger.info(
            f"data_id:{collector_config.bkdata_data_id} was existed in bkdata, sync skipped, collector_config_id: {collector_config.collector_config_id}"
        )
        return
    except ApiResultError as e:
        # data_id 获取失败，说明在计算平台中没创建过，需要创建
        logger.warning(
            "get bkdata deploy summary failed, will try to create deploy plan, "
            "data_id: %s, collector_config_id: %s, bk_biz_id: %s, bk_tenant_id: %s, code: %s, err: %s",
            collector_config.bk_data_id,
            collector_config.collector_config_id,
            bk_biz_id,
            bk_tenant_id,
            getattr(e, "code", None),
            e,
        )

    # 获取采集项的维护人员maintainers, 请求bkdata的platform_username
    collector_maintainers_and_platform_username = get_collector_maintainers_and_platform_username(
        collector_config=collector_config,
        bk_biz_id=bk_biz_id,
        bk_tenant_id=bk_tenant_id,
        platform_username=platform_username,
    )
    maintainers = collector_maintainers_and_platform_username["maintainers"]
    platform_username = collector_maintainers_and_platform_username["platform_username"]
    if not maintainers or not platform_username:
        logger.error(
            "sync data_id:%s to bkdata skipped, collector_config_id: %s, bk_biz_id: %s, "
            "bk_tenant_id: %s, maintainers: %s, platform_username: %s",
            collector_config.bk_data_id,
            collector_config.collector_config_id,
            bk_biz_id,
            bk_tenant_id,
            maintainers,
            platform_username,
        )
        if raise_exception:
            raise CreateBkdataDataIdException(
                CreateBkdataDataIdException.MESSAGE.format(index_set_id=collector_config.index_set_id)
            )
        return

    if not (collector_config.collector_config_name_en or collector_config.table_id):
        logger.error(
            f"collector_config {collector_config.collector_config_id} dont have enough raw_data_name to create deploy plan"
        )
        return

    with ignored(Exception):
        _, table_id = collector_config.table_id.split(".")

    # 数据名称统一添加 bklog 前缀，避免冲突
    raw_data_name = collector_config.collector_config_name_en or table_id
    raw_data_name = "bklog_" + raw_data_name

    # 这里可能遇到的exception有:
    # - 权限不足, 无法创建, 可以看下计算平台的权限与CC的业务运维权限人员是否能对应
    # - 解析关联的channel_id失败，[1500004] 对象不存在：databus_channel[name=xxx], 链路新增了kafka集群, 需要联系计算平台同步
    try:
        BkDataAccessApi.deploy_plan_post(
            params={
                "bk_username": platform_username or collector_config.get_updated_by(),
                "data_scenario": BKDATA_DATA_SCENARIO,
                "data_scenario_id": BKDATA_DATA_SCENARIO_ID,
                "permission": BKDATA_PERMISSION,
                "bk_biz_id": bk_biz_id,
                "description": collector_config.description,
                "access_raw_data": {
                    "tags": BKDATA_TAGS,
                    "raw_data_name": raw_data_name,
                    "maintainer": ",".join(maintainers),
                    "raw_data_alias": collector_config.collector_config_name,
                    "data_source_tags": BKDATA_DATA_SOURCE_TAGS,
                    "data_region": BKDATA_DATA_REGION,
                    "data_source": BKDATA_DATA_SOURCE,
                    "data_encoding": META_DATA_ENCODING,  # 接入到计算平台是经过的kafka，此时kafka中的数据已经是utf-8，所以这里应该固定编码
                    "sensitivity": BKDATA_DATA_SENSITIVITY,
                    "description": collector_config.description,
                    "preassigned_data_id": collector_config.bk_data_id,
                },
            },
            bk_tenant_id=bk_tenant_id,
        )
        collector_config.bkdata_data_id = collector_config.bk_data_id
        collector_config.save(update_fields=["bkdata_data_id"])
        logger.info(
            f"sync data_id:{collector_config.bkdata_data_id} to bkdata success, collector_config_id: {collector_config.collector_config_id}"
        )
    except Exception as e:
        if raise_exception:
            raise CreateBkdataDataIdException(
                CreateBkdataDataIdException.MESSAGE.format(index_set_id=collector_config.index_set_id)
            )
        logger.error(
            f"sync data_id:{collector_config.bkdata_data_id} to bkdata failed, collector_config_id: {collector_config.collector_config_id}, err: {e}"
        )


@periodic_task(run_every=crontab(minute="30", hour="3"))
def review_bkdata_data_id():
    """
    检测采集项bkdata_id: 处理未同步到数据平台的data_id
    """
    if not FeatureToggleObject.switch(name=FEATURE_BKDATA_DATAID):
        return
    toggle = FeatureToggleObject.toggle(FEATURE_BKBASE_V4_DATA_SYNC)
    status = toggle.status if toggle else None
    # on/off 与业务无关，循环外读一次状态；on 用 none() 避免扫描采集项
    collector_configs = (
        CollectorConfig.objects.none()
        if status == "on"
        else CollectorConfig.objects.filter(bkdata_data_id__isnull=True)
    )
    need_business_toggle = status not in ("off", None)
    for collector_config in collector_configs:
        # 命中 V4 数据同步方式的业务不参与 V3 补偿注册，支持按业务灰度
        if need_business_toggle and FeatureToggleObject.switch(
            FEATURE_BKBASE_V4_DATA_SYNC, collector_config.get_bk_biz_id()
        ):
            continue

        if collector_config.bkdata_data_id_sync_times >= MAX_CREATE_BKDATA_DATA_ID_FAIL_COUNT:
            logger.error(
                "%s Creating bkdata_data_id exceeded the maximum number of retries: %s",
                collector_config.collector_config_name,
                MAX_CREATE_BKDATA_DATA_ID_FAIL_COUNT,
            )
            continue

        try:
            create_bkdata_data_id(collector_config, raise_exception=True)
        except Exception as e:  # pylint: disable=broad-except
            logger.error("%s create bkdata data_id failed: %s", collector_config.collector_config_name, e)
            collector_config.bkdata_data_id_sync_times += 1
        else:
            collector_config.bkdata_data_id_sync_times = 0

        collector_config.save(update_fields=["bkdata_data_id_sync_times"])


@periodic_task(run_every=crontab(minute="*/30"))
def review_clean():
    """
    定期同步计算平台入库列表
    """
    if not FeatureToggleObject.switch(name=SCENARIO_BKDATA):
        return
    collector_configs = CollectorConfig.objects.filter(bkdata_data_id__isnull=False)
    for collector_config in collector_configs:
        with ignored(Exception, log_exception=True):
            BKDataCleanUtils(raw_data_id=collector_config.bkdata_data_id).update_or_create_clean(
                collector_config_id=collector_config.collector_config_id,
                bk_biz_id=collector_config.bk_biz_id,
                category_id=collector_config.category_id,
            )


@high_priority_task(ignore_result=True)
def sync_clean(bk_biz_id: int):
    try:
        collector_configs = CollectorConfig.objects.filter(bk_biz_id=bk_biz_id, bkdata_data_id__isnull=False)
        for collector_config in collector_configs:
            with ignored(Exception, log_exception=True):
                BKDataCleanUtils(raw_data_id=collector_config.bkdata_data_id).update_or_create_clean(
                    collector_config_id=collector_config.collector_config_id,
                    bk_biz_id=collector_config.bk_biz_id,
                    category_id=collector_config.category_id,
                )
    except Exception as e:  # pylint: disable=broad-except
        logger.error(f"bk_biz_id: {bk_biz_id} get collector_configs failed: {e}")
    finally:
        BKDataCleanUtils.unlock_sync_clean(bk_biz_id=bk_biz_id)


def get_collector_maintainers_and_platform_username(
    collector_config: CollectorConfig, bk_biz_id: int, bk_tenant_id: str = None, platform_username: str = None
) -> dict[str, Any]:
    """
    获取当前采集项的维护人(maintainers)
    以及请求bkdata的用户名(platform_username)
    这里指定传bk_biz_id是因为非bkcc的业务会转换成关联bkcc的业务, 避免二次查关联
    """
    result = {
        "maintainers": set(),
        "platform_username": platform_username,
    }

    params = {
        "biz_property_filter": {
            "condition": "AND",
            "rules": [
                {
                    "field": "bk_biz_id",
                    "operator": "equal",
                    "value": bk_biz_id,
                },
            ],
        },
        "fields": ["bk_biz_maintainer"],
    }
    app_list = CCApi.get_app_list(params, bk_tenant_id=bk_tenant_id)
    if app_list and app_list["info"]:
        for maintainer in app_list["info"][0].get("bk_biz_maintainer", "").split(","):
            if not maintainer:
                continue
            result["maintainers"].add(maintainer)
    # 去除ADMIN_REQUEST_USER
    if ADMIN_REQUEST_USER in result["maintainers"] and len(result["maintainers"]) > 1:
        result["maintainers"].discard(ADMIN_REQUEST_USER)

    # 如果创建人在业务运维人员中，则使用创建人
    if collector_config.created_by in result["maintainers"]:
        result["platform_username"] = collector_config.created_by
    # 如果指定了平台运维人员，且在业务运维人员中，则使用指定的平台运维人员, 否则使用业务运维人员中的一个
    elif result["maintainers"] and (not platform_username or platform_username not in result["maintainers"]):
        result["platform_username"] = sorted(result["maintainers"])[0]
    else:
        result["platform_username"] = platform_username

    # 最后添加创建人和更新人, 是因为创建人和更新人可能不在业务运维人员中, 没有bkdata的权限导致platform_username没有权限
    if collector_config.created_by:
        result["maintainers"].add(collector_config.created_by)
    if collector_config.updated_by:
        result["maintainers"].add(collector_config.updated_by)
    return result
