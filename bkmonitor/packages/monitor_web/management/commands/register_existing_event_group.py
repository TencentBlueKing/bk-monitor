"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from constants.data_source import DataTypeLabel
from metadata import config, models
from metadata.models.space.constants import EtlConfigs, SpaceTypes
from monitor_web.constants import EVENT_TYPE
from monitor_web.models.custom_report import CustomEventGroup


class Command(BaseCommand):
    help = "Register a platform custom event group for an existing external event table."

    def add_arguments(self, parser):
        parser.add_argument("--bk-tenant-id", required=True)
        parser.add_argument("--bk-biz-id", required=True, type=int)
        parser.add_argument("--bk-data-id", required=True, type=int)
        parser.add_argument("--table-id", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--operator", required=True)

    def handle(self, *args, **options):
        tenant_id = options["bk_tenant_id"]
        biz_id = options["bk_biz_id"]
        data_id = options["bk_data_id"]
        table_id = options["table_id"]
        name = options["name"]
        operator = options["operator"]
        if (
            biz_id <= 0
            or data_id <= 0
            or not name.strip()
            or len(name) > 128
            or not operator.strip()
            or len(operator) > 32
        ):
            raise CommandError("Invalid business ID, data ID, event group name or operator.")

        identity = {"bk_tenant_id": tenant_id, "bk_biz_id": biz_id, "bk_data_id": data_id, "table_id": table_id}
        related = Q(bk_data_id=data_id) | Q(table_id=table_id)
        web_groups = CustomEventGroup.origin_objects.filter(related, bk_tenant_id=tenant_id)

        # Serialize registration for the same source. Commit Metadata first so SaaS
        # never publishes a group backed by an uncommitted Metadata row.
        with transaction.atomic(using=config.DATABASE_CONNECTION_NAME):
            source = (
                models.DataSource.objects.select_for_update()
                .filter(
                    bk_tenant_id=tenant_id,
                    bk_data_id=data_id,
                    space_uid=f"{SpaceTypes.BKCC.value}__{biz_id}",
                    etl_config=EtlConfigs.BK_CUSTOM_FORMAT.value,
                    type_label=DataTypeLabel.EVENT,
                    is_custom_source=True,
                    is_enable=True,
                    is_platform_data_id=True,
                )
                .first()
            )
            if source is None:
                raise CommandError("The owning business must have an enabled platform external event source.")

            table = models.ResultTable.objects.filter(
                bk_tenant_id=tenant_id,
                table_id=table_id,
                bk_biz_id=0,
                default_storage=models.ClusterInfo.TYPE_ES,
                is_custom_table=True,
                is_builtin=False,
                is_enable=True,
                is_deleted=False,
            ).first()
            relations = models.DataSourceResultTable.objects.filter(bk_tenant_id=tenant_id, table_id=table_id)
            if table is None or list(relations.values_list("bk_data_id", flat=True)) != [data_id]:
                raise CommandError("The target must be an enabled global ES table bound to this data source.")
            if not models.ESStorage.objects.filter(bk_tenant_id=tenant_id, table_id=table_id).exists():
                raise CommandError("The target table has no ES storage binding.")

            existing = list(models.EventGroup.objects.filter(related, bk_tenant_id=tenant_id))
            if existing:
                if (
                    len(existing) != 1
                    or not models.EventGroup.objects.filter(
                        pk=existing[0].pk, is_delete=False, is_enable=True, **identity
                    ).exists()
                ):
                    raise CommandError("The data source or table has a conflicting Metadata event group.")
                group = existing[0]
            else:
                if web_groups.exists():
                    raise CommandError("The data source or table already has a SaaS event group.")
                try:
                    name_fields = models.EventGroup.pre_check(table.label, data_id, name, biz_id, tenant_id)
                except ValueError as error:
                    raise CommandError(str(error)) from error
                _, group = models.EventGroup._create(
                    **identity,
                    **name_fields,
                    custom_group_name=name,
                    label=table.label,
                    operator=operator,
                    is_split_measurement=False,
                    is_need_deploy_collector_config=False,
                )

        with transaction.atomic():
            if web_groups.exclude(pk=group.pk).exists():
                raise CommandError("The data source or table has a conflicting SaaS event group.")
            web_identity = dict(
                identity, is_platform=True, type=EVENT_TYPE.CUSTOM_EVENT, is_enable=True, is_deleted=False
            )
            web_group, _ = CustomEventGroup.origin_objects.get_or_create(
                pk=group.pk,
                defaults=dict(
                    web_identity,
                    name=group.event_group_name,
                    scenario=group.label,
                    data_label=table.data_label or "",
                    create_user=operator,
                ),
            )
            if any(getattr(web_group, key) != value for key, value in web_identity.items()):
                raise CommandError("The SaaS group does not match the existing Metadata event group.")

        self.stdout.write(f"Registered event group {group.pk} for {table_id}.")
