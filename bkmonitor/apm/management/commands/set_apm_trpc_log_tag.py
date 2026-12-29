"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.core.management import BaseCommand, CommandError

from apm.models import LogDataSource
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from core.drf_resource import api
from core.errors.api import BKAPIError

TRPC_TAG = "trpc"


def get_log_source(bk_biz_id: int, app_name: str) -> LogDataSource:
    try:
        source = LogDataSource.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
    except LogDataSource.DoesNotExist as exc:
        raise CommandError("指定应用没有日志数据源") from exc
    except LogDataSource.MultipleObjectsReturned as exc:
        raise CommandError("指定应用有多个日志数据源，无法确定更新目标") from exc

    if source.is_shared:
        raise CommandError("共享日志数据源不支持按单应用设置标签")
    if not source.is_ready() or not source.collector_config_id or not source.index_set_id:
        raise CommandError("日志数据源尚未就绪或缺少采集项、索引集 ID")
    return source


def get_collector(source: LogDataSource, tenant: str) -> tuple[str, set[str]]:
    # 索引集详情接口只查未绑定采集项的索引集。采集项列表支持按 ID 过滤，并返回关联索引集的标签。
    collectors = api.log_search.list_collectors(
        bk_tenant_id=tenant,
        bk_biz_id=source.bk_biz_id,
        bk_data_id=source.bk_data_id,
        collector_id_list=str(source.collector_config_id),
        ignore_display_config=True,
    )
    if not isinstance(collectors, list) or len(collectors) != 1:
        raise CommandError(f"未找到唯一匹配的日志采集项，collector_config_id={source.collector_config_id}")
    collector = collectors[0]
    if (
        collector.get("custom_type") != "otlp_log"
        or str(collector.get("collector_config_id")) != str(source.collector_config_id)
        or str(collector.get("bk_biz_id")) != str(source.bk_biz_id)
        or str(collector.get("bk_data_id")) != str(source.bk_data_id)
        or str(collector.get("index_set_id")) != str(source.index_set_id)
        or not collector.get("collector_config_name")
    ):
        raise CommandError("日志采集项与应用的 OTLP 日志数据源不匹配")
    tags = collector.get("tags")
    if not isinstance(tags, list) or any(not isinstance(tag, dict) or not tag.get("name") for tag in tags):
        raise CommandError("日志平台未返回有效的索引集标签，无法核对")
    return collector["collector_config_name"], {tag["name"] for tag in tags}


class Command(BaseCommand):
    help = "将指定 APM 应用的日志自定义上报标签设为 trpc，启用日志平台的 tRPC 默认检索配置"

    def add_arguments(self, parser):
        parser.add_argument("--bk-biz-id", "--bk_biz_id", type=int, required=True, help="业务或空间 ID")
        parser.add_argument("--app-name", "--app_name", required=True, help="APM 应用英文名")
        parser.add_argument("--dry-run", action="store_true", help="只核对采集项和索引集标签")
        parser.add_argument(
            "--replace-report-tags", action="store_true", help="存在其他标签时也将自定义上报标签替换为 trpc"
        )

    def handle(self, *args, **options):
        bk_biz_id: int = options["bk_biz_id"]
        app_name: str = options["app_name"].strip()
        if not bk_biz_id or not app_name:
            raise CommandError("请指定有效的业务或空间 ID 和应用英文名")

        source = get_log_source(bk_biz_id, app_name)
        try:
            tenant = bk_biz_id_to_bk_tenant_id(bk_biz_id)
        except ValueError as exc:
            raise CommandError("无法确定业务所属租户") from exc
        if not tenant:
            raise CommandError("业务缺少租户归属")

        try:
            collector_name, tags = get_collector(source, tenant)
        except BKAPIError as exc:
            raise CommandError(f"查询日志采集项失败：{exc}") from exc

        self.stdout.write(
            f"bk_biz_id={bk_biz_id} app_name={source.app_name} collector_config_id={source.collector_config_id} "
            f"index_set_id={source.index_set_id} 当前可见标签={sorted(tags)} 目标上报标签={TRPC_TAG}"
        )
        # 详情不区分用户标签和上报标签，不能把所有可见标签原样回传，也不能凭同名标签判断已生效。
        if tags - {TRPC_TAG} and not options["replace_report_tags"]:
            message = "存在其他标签，确认替换全部自定义上报标签后再加 --replace-report-tags"
            if not options["dry_run"]:
                raise CommandError(message)
            self.stdout.write(message)
        if options["dry_run"]:
            return

        try:
            updated = api.log_search.update_custom_report(
                bk_tenant_id=tenant,
                collector_config_id=source.collector_config_id,
                collector_config_name=collector_name,
                preserve_base_fields=["category_id", "description", "is_display"],
                tags=[TRPC_TAG],
            )
        except BKAPIError as exc:
            raise CommandError(f"更新日志上报标签失败：{exc}") from exc

        if updated is False:
            raise CommandError("日志平台返回更新失败")
        try:
            _, current_tags = get_collector(source, tenant)
        except (BKAPIError, CommandError) as exc:
            raise CommandError(f"已提交更新，但回读校验失败：{exc}") from exc
        if TRPC_TAG not in current_tags:
            raise CommandError("已提交更新，但回读校验失败，未查到 trpc 标签，请核对日志平台版本")
        self.stdout.write(self.style.SUCCESS("已设置 trpc 上报标签"))
