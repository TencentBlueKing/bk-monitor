"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.conf import settings
from django.core.management import BaseCommand, CommandError

from api.bkdata.default import list_bkbase_namespaces
from apm.models import ApmApplication
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from constants.common import DEFAULT_TENANT_ID
from constants.data_source import DATA_LINK_V4_VERSION_NAME
from core.drf_resource import api
from core.errors.api import BKAPIError
from metadata.models import DataSource
from metadata.models.data_link.constants import BKBASE_NAMESPACE_BK_LOG, BKBASE_NAMESPACE_BK_MONITOR
from metadata.models.data_link.utils import find_registered_bkdata_data_id_name

MANAGED_NAMESPACES = (BKBASE_NAMESPACE_BK_LOG, BKBASE_NAMESPACE_BK_MONITOR)


class Command(BaseCommand):
    help = "将一个 APM 应用的独占 V4 Trace Data ID 登记到 BKBase 项目，保留原链路；未指定 --namespace 时使用空间关联业务的唯一项目"

    def add_arguments(self, parser):
        parser.add_argument("--bk-biz-id", "--bk_biz_id", type=int, required=True, help="APM 所属业务或空间 ID")
        parser.add_argument("--app-name", "--app_name", required=True, help="APM 应用名称")
        parser.add_argument(
            "--namespace",
            help="目标 BKBase 项目英文名；指定后按目标项目自身的所属业务登记，"
            "不要求空间关联 CMDB 业务；未指定时按空间关联 CMDB 业务自动选择唯一项目",
        )
        parser.add_argument(
            "--target-bk-biz-id",
            "--target_bk_biz_id",
            type=int,
            help="与 --namespace 一起指定目标项目所属业务 ID，传入后不再反查项目归属",
        )
        parser.add_argument("--dry-run", action="store_true", help="检查数据源并预览下发参数，不提交下发")

    def handle(self, *args, **options):
        bk_biz_id = options["bk_biz_id"]
        app_name = options["app_name"]
        namespace = options["namespace"]
        target_biz_id = options["target_bk_biz_id"]
        if not bk_biz_id:
            raise CommandError("请指定有效的业务或空间 ID")
        if namespace is not None:
            namespace = namespace.strip()
            if not namespace or len(namespace) > 64:
                raise CommandError("请指定有效的目标 BKBase 项目，长度为 1 至 64 个字符")
            if namespace in MANAGED_NAMESPACES:
                raise CommandError(f"不能将 Trace Data ID 登记到平台受管命名空间 {namespace!r}")
        if target_biz_id is not None:
            if namespace is None:
                raise CommandError("--target-bk-biz-id 必须与 --namespace 一起指定")
            if target_biz_id <= 0:
                raise CommandError("--target-bk-biz-id 必须是正整数")

        application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
        if application is None:
            raise CommandError(f"APM 应用不存在：{bk_biz_id}:{app_name}")
        trace = application.trace_datasource
        if trace is None or trace.bk_data_id <= 0:
            raise CommandError("应用尚未创建 Trace Data ID")
        if trace.is_shared:
            raise CommandError("共享 Trace Data ID 包含其他应用的数据，不支持按单应用下发")

        tenant = application.bk_tenant_id if settings.ENABLE_MULTI_TENANT_MODE else DEFAULT_TENANT_ID
        if not tenant:
            raise CommandError("APM 应用缺少租户归属")
        source = DataSource.objects.filter(bk_tenant_id=tenant, bk_data_id=trace.bk_data_id).first()
        if source is None:
            raise CommandError(f"本租户不存在 Trace Data ID {trace.bk_data_id}")
        # 批量迁移时 APM 的版本标记可能未同步，DataId 也可能在切换前已登记，以 Metadata 的链路版本为准。
        if source.datalink_version != DATA_LINK_V4_VERSION_NAME:
            raise CommandError("应用 Trace 尚未接入 BKBase V4")
        if not any(find_registered_bkdata_data_id_name(source, ns) for ns in MANAGED_NAMESPACES):
            raise CommandError(f"Trace Data ID {trace.bk_data_id} 尚未在本租户的 bklog 或 bkmonitor 登记")

        try:
            if target_biz_id is not None:
                self.stdout.write(self.style.WARNING("直接使用指定的目标项目和业务 ID，未核验项目归属"))
            elif namespace is not None:
                target_biz_id = self.resolve_explicit_namespace(tenant, namespace)
            else:
                target_biz_id = self.resolve_business(bk_biz_id, tenant)
                namespace = self.resolve_namespace(tenant, target_biz_id)
        except (BKAPIError, ValueError) as exc:
            raise CommandError(f"查询目标 BKBase 项目失败：{exc}") from exc

        self.stdout.write(
            f"tenant={tenant}, app={bk_biz_id}:{app_name}, bk_data_id={trace.bk_data_id}, "
            f"target_bk_biz_id={target_biz_id}, namespace={namespace}"
        )
        if options["dry_run"]:
            self.stdout.write("预览完成，未提交下发")
            return

        try:
            result = source.apply_to_namespace(target_namespace=namespace, bk_biz_id=target_biz_id)
        except (BKAPIError, ValueError) as exc:
            raise CommandError(f"下发 Trace Data ID 失败：{exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"BKBase 已受理下发：{namespace}/{result['name']}，资源异步就绪"))

    @staticmethod
    def resolve_business(bk_biz_id: int, tenant: str) -> int:
        if bk_biz_id > 0 and not settings.ENABLE_MULTI_TENANT_MODE:
            return bk_biz_id
        space = SpaceApi.get_space_detail(bk_biz_id=bk_biz_id)
        if space and bk_biz_id < 0:
            if settings.ENABLE_MULTI_TENANT_MODE and space.bk_tenant_id != tenant:
                raise CommandError(f"空间 {bk_biz_id} 不属于应用租户")
            related_ids = {
                resource["resource_id"]
                for resource in space.extend.get("resources", [])
                if resource["resource_type"] == SpaceTypeEnum.BKCC.value
            }
            if len(related_ids) > 1:
                raise CommandError(
                    f"空间 {bk_biz_id} 关联多个 CMDB 业务，无法确定目标业务，请通过 --namespace 指定目标 BKBase 项目"
                )
            space = (
                SpaceApi.get_space_detail(space_uid=f"{SpaceTypeEnum.BKCC.value}__{related_ids.pop()}")
                if related_ids
                else None
            )
        if space is None or space.bk_biz_id <= 0:
            raise CommandError(f"空间 {bk_biz_id} 没有可用的关联 CMDB 业务，请通过 --namespace 指定目标 BKBase 项目")
        if settings.ENABLE_MULTI_TENANT_MODE and space.bk_tenant_id != tenant:
            raise CommandError(f"空间 {bk_biz_id} 的关联业务不属于应用租户")
        return space.bk_biz_id

    @staticmethod
    def resolve_namespace(tenant: str, target_biz_id: int) -> str:
        def belongs_to_business(project: dict) -> bool:
            spec = project.get("spec") or {}
            return str(spec.get("bk_biz_id", spec.get("bkBizId"))) == str(target_biz_id)

        candidates = set()
        for project in list_bkbase_namespaces(tenant):
            name = project["metadata"]["name"]
            if name and name not in MANAGED_NAMESPACES and belongs_to_business(project):
                candidates.add(name)

        if not candidates:
            raise CommandError(f"业务 {target_biz_id} 没有可用的 BKBase 项目，请通过 --namespace 指定目标 BKBase 项目")
        elif len(candidates) != 1:
            raise CommandError(
                f"业务 {target_biz_id} 有多个 BKBase 项目，请通过 --namespace 指定：{', '.join(sorted(candidates))}"
            )
        else:
            (namespace,) = candidates

        # 列表可能来自缓存，下发前用项目详情重新确认业务归属。
        project = api.bkdata.get_namespace(bk_tenant_id=tenant, name=namespace)
        if not belongs_to_business(project):
            raise CommandError(f"BKBase 项目 {namespace!r} 已不属于业务 {target_biz_id}")
        return namespace

    @staticmethod
    def resolve_explicit_namespace(tenant: str, namespace: str) -> int:
        """查询显式指定的目标项目自身配置的所属业务 ID。"""
        project = api.bkdata.get_namespace(bk_tenant_id=tenant, name=namespace)
        spec = (project or {}).get("spec") or {}
        target_biz_id = spec.get("bk_biz_id", spec.get("bkBizId"))
        if target_biz_id in (None, ""):
            raise CommandError(f"BKBase 项目 {namespace!r} 不存在或未配置所属业务")
        try:
            return int(target_biz_id)
        except (TypeError, ValueError) as exc:
            raise CommandError(f"BKBase 项目 {namespace!r} 配置的所属业务 {target_biz_id!r} 无效") from exc
