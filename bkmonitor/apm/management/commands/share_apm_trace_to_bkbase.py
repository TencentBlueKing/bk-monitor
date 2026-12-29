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

from apm.models import ApmApplication
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from constants.common import DEFAULT_TENANT_ID
from constants.data_source import DATA_LINK_V4_VERSION_NAME
from core.drf_resource import api
from core.errors.api import BKAPIError
from core.errors.iam import APIPermissionDeniedError
from metadata.models import DataSource
from metadata.models.data_link.constants import BKBASE_NAMESPACE_BK_LOG, BKBASE_NAMESPACE_BK_MONITOR
from metadata.models.data_link.utils import find_registered_bkdata_data_id_name

MANAGED_NAMESPACES = (BKBASE_NAMESPACE_BK_LOG, BKBASE_NAMESPACE_BK_MONITOR)


class Command(BaseCommand):
    help = "将 APM 应用的独占 V4 Trace Data ID 登记到 BKBase 项目，保留原链路"

    def add_arguments(self, parser):
        parser.add_argument("--bk-biz-id", "--bk_biz_id", type=int, required=True, help="APM 所属业务或空间 ID")
        parser.add_argument("--app-name", "--app_name", required=True, help="APM 应用名称")
        parser.add_argument(
            "--namespace",
            help="目标 BKBase 项目英文名；未指定时按空间关联业务选择用户可见的唯一项目",
        )
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument(
            "--target-bk-biz-id",
            "--target_bk_biz_id",
            type=int,
            help="与 --namespace 一起指定目标项目所属业务 ID，直接使用参数，不查询项目可见性或业务归属",
        )
        target.add_argument(
            "--bk-username",
            "--bk_username",
            help="用于查询可见 BKBase 项目的蓝鲸用户名，需网关允许应用代用户调用；不改变 Metadata 下发身份",
        )
        parser.add_argument("--dry-run", action="store_true", help="检查数据源并预览下发参数，不提交下发")

    def handle(self, *args, **options):
        bk_biz_id = options["bk_biz_id"]
        app_name = options["app_name"]
        namespace = options["namespace"]
        target_biz_id = options["target_bk_biz_id"]
        bk_username = (options["bk_username"] or "").strip()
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
        elif not bk_username:
            raise CommandError("请通过 --bk-username 指定有效的蓝鲸用户名")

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

        if target_biz_id is None:
            namespace, target_biz_id = self.resolve_namespace(tenant, bk_biz_id, namespace, bk_username)
        else:
            self.stdout.write(self.style.WARNING("直接使用指定的目标项目和业务 ID，未核验项目可见性及业务归属"))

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

    @classmethod
    def resolve_namespace(cls, tenant: str, bk_biz_id: int, namespace: str | None, bk_username: str) -> tuple[str, int]:
        """仅在指定用户可见的项目中匹配目标项目或空间关联业务。"""
        try:
            related_biz_id = cls.resolve_business(bk_biz_id, tenant) if namespace is None else None
            namespaces = api.bkdata.list_user_namespaces(bk_tenant_id=tenant, bk_username=bk_username)
        except APIPermissionDeniedError as exc:
            raise CommandError(
                "查询目标 BKBase 项目失败：权限校验未通过，请核对应用代用户调用权限和用户项目权限"
            ) from exc
        except (BKAPIError, ValueError) as exc:
            raise CommandError(f"查询目标 BKBase 项目失败：{exc}") from exc
        if not isinstance(namespaces, list):
            raise CommandError("查询目标 BKBase 项目失败：用户项目列表格式异常")
        projects: dict[str, int] = {}
        for project in namespaces:
            metadata = project.get("metadata") or {}
            name = metadata.get("name")
            if not name or name in MANAGED_NAMESPACES or (namespace is not None and name != namespace):
                continue
            if settings.ENABLE_MULTI_TENANT_MODE and metadata.get("tenant", tenant) != tenant:
                continue

            spec = project.get("spec") or {}
            raw_biz_id = spec.get("bk_biz_id", spec.get("bkBizId"))
            biz_id = int(raw_biz_id) if str(raw_biz_id).isdecimal() else 0
            if biz_id <= 0:
                if namespace is not None:
                    raise CommandError(f"BKBase 项目 {namespace!r} 未配置有效的所属业务")
                continue
            if name in projects and projects[name] != biz_id:
                raise CommandError(f"BKBase 项目 {name!r} 的业务归属冲突")
            projects[name] = biz_id

        if namespace is not None:
            if namespace not in projects:
                raise CommandError(f"BKBase 项目 {namespace!r} 不在指定用户的可选项目范围内")
            return namespace, projects[namespace]

        candidates = sorted(name for name, biz_id in projects.items() if biz_id == related_biz_id)
        if not candidates:
            raise CommandError(
                f"指定用户在业务 {related_biz_id} 下没有可用的 BKBase 项目，请通过 --namespace 指定目标项目"
            )
        if len(candidates) > 1:
            raise CommandError(
                f"业务 {related_biz_id} 有多个 BKBase 项目，请通过 --namespace 指定：{', '.join(candidates)}"
            )
        return candidates[0], projects[candidates[0]]
