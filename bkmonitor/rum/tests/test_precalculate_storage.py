"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rum.core.discover.precalculation.constants import RumGlobalTablePrefix, RumPrecalculateStorageConfig
from rum.core.discover.precalculation.storage import GLOBAL_CONFIG_BK_BIZ_ID, RumPrecalculateStorage
from rum.models.datalink import DataLink


class TestWorkerCrontabRegistration:
    def test_rum_precalculate_crontab_points_to_rum_task_tasks(self):
        worker_path = Path(__file__).resolve().parents[2] / "config" / "role" / "worker.py"
        content = worker_path.read_text(encoding="utf-8")
        assert '"rum.task.tasks.check_rum_pre_calculate_fields_update"' in content
        assert '"rum_web.tasks.check_rum_pre_calculate_fields_update"' not in content


class TestDataLinkModel:
    def test_bk_biz_id_is_unique(self):
        field = DataLink._meta.get_field("bk_biz_id")
        assert field.unique is True

    def test_create_global_uses_get_or_create(self):
        fake_datalink = SimpleNamespace(bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID, pre_calculate_config={"cluster": []})
        with patch.object(DataLink.objects, "get_or_create", return_value=(fake_datalink, True)) as mock_get_or_create:
            result = DataLink.create_global(pre_calculate_config={"cluster": []})
        assert result is fake_datalink
        mock_get_or_create.assert_called_once_with(
            bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
            defaults={"pre_calculate_config": {"cluster": []}},
        )


class TestCreateDefaultAndGetDataLink:
    def test_get_datalink_skips_write_when_table_kind_exists(self):
        existing = SimpleNamespace(
            pk=1,
            bk_biz_id=0,
            pre_calculate_config={
                "cluster": [
                    {"cluster_id": 10, "table_name": f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_1"},
                ]
            },
        )
        with (
            patch.object(DataLink, "get_data_link", return_value=existing),
            patch.object(RumPrecalculateStorage, "_create_default") as mock_create_default,
        ):
            result = RumPrecalculateStorage.get_datalink_or_none(bk_biz_id=2, table_kind="session")

        assert result is existing
        mock_create_default.assert_not_called()

    def test_create_default_initializes_both_session_and_view_for_global(self):
        captured = {}

        def fake_create_global(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(pk=1, bk_biz_id=0, pre_calculate_config=kwargs["pre_calculate_config"])

        with (
            patch("rum.core.discover.precalculation.storage.RumApplicationHelper.get_default_cluster_id", return_value=42),
            patch.object(DataLink, "create_global", side_effect=fake_create_global) as mock_create_global,
        ):
            result = RumPrecalculateStorage._create_default(bk_biz_id=2, table_kind="session", datalink=None)

        mock_create_global.assert_called_once()
        clusters = captured["pre_calculate_config"]["cluster"]
        assert len(clusters) == RumPrecalculateStorage.DEFAULT_STORAGE_DISPERSED_COUNT * 2
        session_tables = [c for c in clusters if "session" in c["table_name"]]
        view_tables = [c for c in clusters if "view" in c["table_name"]]
        assert len(session_tables) == RumPrecalculateStorage.DEFAULT_STORAGE_DISPERSED_COUNT
        assert len(view_tables) == RumPrecalculateStorage.DEFAULT_STORAGE_DISPERSED_COUNT
        assert result.pre_calculate_config == captured["pre_calculate_config"]

    def test_create_default_assigns_new_dict_and_uses_update_fields_on_existing_datalink(self):
        original_config = {
            "cluster": [
                {"cluster_id": 42, "table_name": f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_{i + 1}"}
                for i in range(5)
            ]
        }
        locked_datalink = MagicMock()
        locked_datalink.pk = 7
        locked_datalink.pre_calculate_config = original_config

        qs_mock = MagicMock()
        qs_mock.get.return_value = locked_datalink

        with (
            patch("rum.core.discover.precalculation.storage.RumApplicationHelper.get_default_cluster_id", return_value=42),
            patch("rum.core.discover.precalculation.storage.transaction.atomic", return_value=nullcontext()),
            patch.object(DataLink.objects, "select_for_update", return_value=qs_mock),
        ):
            result = RumPrecalculateStorage._create_default(bk_biz_id=2, table_kind="view", datalink=locked_datalink)

        assert result is locked_datalink
        # Must assign a new dict rather than mutating original_config in place
        assert locked_datalink.pre_calculate_config is not original_config
        assert len(original_config["cluster"]) == 5
        assert len(locked_datalink.pre_calculate_config["cluster"]) == 10
        locked_datalink.save.assert_called_once_with(update_fields=["pre_calculate_config"])


class TestListNodesNoShrunkRing:
    def test_list_nodes_aborts_when_any_table_creation_fails(self):
        cluster_infos = [
            {"table_name": f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_{i + 1}", "cluster_id": 10}
            for i in range(5)
        ]

        def fake_create(bk_biz_id, storage_id, table_name, table_kind, bk_tenant_id=None):
            if table_name.endswith("_auto_3"):
                raise RuntimeError("metadata timeout")
            return SimpleNamespace(table_id=table_name, storage_cluster_id=storage_id)

        with (
            patch.object(RumPrecalculateStorage, "fetch_cluster_simple_infos", return_value=cluster_infos),
            patch("rum.core.discover.precalculation.storage.ESStorage.objects.filter", return_value=[]),
            patch.object(RumPrecalculateStorage, "create_storage_table", side_effect=fake_create),
        ):
            hash_ring, node_mapping, id_mapping = RumPrecalculateStorage.list_nodes(
                bk_biz_id=2, table_kind="session", need_client=False, bk_tenant_id="tenant_a"
            )

        assert hash_ring is None
        assert node_mapping is None
        assert id_mapping is None

    def test_list_nodes_aborts_when_any_client_fails(self):
        cluster_infos = [
            {"table_name": f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_{i + 1}", "cluster_id": 10}
            for i in range(5)
        ]
        storages = []
        for idx, ci in enumerate(cluster_infos):
            st = MagicMock()
            st.table_id = ci["table_name"]
            st.storage_cluster_id = ci["cluster_id"]
            if idx == 2:
                st.get_client.side_effect = RuntimeError("es unreachable")
            else:
                st.get_client.return_value = object()
            storages.append(st)

        with (
            patch.object(RumPrecalculateStorage, "fetch_cluster_simple_infos", return_value=cluster_infos),
            patch("rum.core.discover.precalculation.storage.ESStorage.objects.filter", return_value=storages),
        ):
            hash_ring, node_mapping, id_mapping = RumPrecalculateStorage.list_nodes(
                bk_biz_id=2, table_kind="session", need_client=True, bk_tenant_id="tenant_a"
            )

        assert hash_ring is None
        assert node_mapping is None
        assert id_mapping is None


class TestMultiTenantAndFieldsUpdate:
    def test_handle_fields_update_includes_global_datalink_and_propagates_tenant(self):
        table_name = f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_1"
        global_datalink = SimpleNamespace(
            bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
            pre_calculate_config={"cluster": [{"table_name": table_name, "cluster_id": 99}]},
        )
        storage_a = SimpleNamespace(table_id=table_name, storage_cluster_id=10, bk_tenant_id="tenant_a")

        with (
            patch.object(DataLink.objects, "all", return_value=[global_datalink]),
            patch("rum.core.discover.precalculation.storage.ESStorage.objects.filter", return_value=[storage_a]),
            patch(
                "rum.core.discover.precalculation.storage.resource.metadata.query_result_table_source",
                return_value={"field_list": []},
                create=True,
            ) as mock_query_rt,
            patch.object(RumPrecalculateStorage, "update_result_table") as mock_update_rt,
        ):
            RumPrecalculateStorage.handle_fields_update("session")

        mock_query_rt.assert_called_once_with(table_id=table_name, bk_tenant_id="tenant_a")
        mock_update_rt.assert_called_once_with(
            table_name=table_name,
            storage_cluster_id=99,
            table_kind="session",
            bk_tenant_id="tenant_a",
        )

    def test_create_storage_table_fallback_uses_resolved_tenant_id(self):
        table_name = f"{RumGlobalTablePrefix.PRECALCULATE_VIEW}_auto_1"
        created_storage = SimpleNamespace(table_id=table_name, storage_cluster_id=10, bk_tenant_id="tenant_b")

        filter_mock = MagicMock()
        filter_mock.first.return_value = None

        with (
            patch("rum.core.discover.precalculation.storage.ESStorage.objects.filter", return_value=filter_mock),
            patch.object(RumPrecalculateStorage, "create_data_id", return_value=12345),
            patch(
                "rum.core.discover.precalculation.storage.resource.metadata.create_result_table",
                side_effect=ValueError("结果表已经存在"),
                create=True,
            ),
            patch(
                "rum.core.discover.precalculation.storage.ESStorage.objects.create",
                return_value=created_storage,
            ) as mock_es_create,
            patch("rum.core.discover.precalculation.storage.get_global_user", return_value="admin"),
        ):
            result = RumPrecalculateStorage.create_storage_table(
                bk_biz_id=2,
                storage_id=10,
                table_name=table_name,
                table_kind="view",
                bk_tenant_id="tenant_b",
            )

        assert result is created_storage
        assert mock_es_create.call_args.kwargs["bk_tenant_id"] == "tenant_b"

    def test_update_result_table_uses_passed_tenant_id(self):
        table_name = f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_1"
        with (
            patch(
                "rum.core.discover.precalculation.storage.resource.metadata.modify_result_table",
                create=True,
            ) as mock_modify,
            patch("rum.core.discover.precalculation.storage.get_global_user", return_value="tenant_admin") as mock_user,
        ):
            RumPrecalculateStorage.update_result_table(
                table_name=table_name,
                storage_cluster_id=99,
                table_kind="session",
                bk_tenant_id="tenant_c",
            )

        mock_user.assert_called_once_with(bk_tenant_id="tenant_c")
        payload = mock_modify.call_args.args[0]
        assert payload["bk_tenant_id"] == "tenant_c"
        assert payload["operator"] == "tenant_admin"
        assert payload["table_id"] == table_name
        assert len(payload["field_list"]) <= len(RumPrecalculateStorageConfig.get_table_schema("session"))

    def test_handle_fields_update_skips_when_effective_schema_and_cluster_match(self):
        table_name = f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_1"
        global_datalink = SimpleNamespace(
            bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
            pre_calculate_config={"cluster": [{"table_name": table_name, "cluster_id": 10}]},
        )
        storage = SimpleNamespace(table_id=table_name, storage_cluster_id=10, bk_tenant_id="tenant_a")
        metadata_field_list = [
            {
                "field_name": f["field_name"],
                "type": f["field_type"],
                "tag": f["tag"],
                "option": f.get("option"),
            }
            for f in RumPrecalculateStorage._get_effective_table_schema("session")
        ] + [{"field_name": "time", "type": "timestamp", "tag": "timestamp", "option": {}}]

        with (
            patch.object(DataLink.objects, "all", return_value=[global_datalink]),
            patch("rum.core.discover.precalculation.storage.ESStorage.objects.filter", return_value=[storage]),
            patch(
                "rum.core.discover.precalculation.storage.resource.metadata.query_result_table_source",
                return_value={"field_list": metadata_field_list},
                create=True,
            ),
            patch.object(RumPrecalculateStorage, "update_result_table") as mock_update_rt,
        ):
            RumPrecalculateStorage.handle_fields_update("session")

        mock_update_rt.assert_not_called()

    def test_handle_fields_update_continues_when_single_datalink_tenant_resolution_fails(self):
        table_name = f"{RumGlobalTablePrefix.PRECALCULATE_SESSION}_auto_1"
        bad_biz_datalink = SimpleNamespace(
            bk_biz_id=999999,
            pre_calculate_config={"cluster": [{"table_name": "rum_bad_session_1", "cluster_id": 10}]},
        )
        global_datalink = SimpleNamespace(
            bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
            pre_calculate_config={"cluster": [{"table_name": table_name, "cluster_id": 99}]},
        )
        storage = SimpleNamespace(table_id=table_name, storage_cluster_id=10, bk_tenant_id="tenant_a")

        with (
            patch.object(DataLink.objects, "all", return_value=[bad_biz_datalink, global_datalink]),
            patch.object(
                RumPrecalculateStorage,
                "_resolve_tenant_id",
                side_effect=ValueError("convert bk_biz_id to bk_tenant_id failed"),
            ),
            patch("rum.core.discover.precalculation.storage.ESStorage.objects.filter", return_value=[storage]),
            patch(
                "rum.core.discover.precalculation.storage.resource.metadata.query_result_table_source",
                return_value={"field_list": []},
                create=True,
            ),
            patch.object(RumPrecalculateStorage, "update_result_table") as mock_update_rt,
        ):
            RumPrecalculateStorage.handle_fields_update("session")

        mock_update_rt.assert_called_once_with(
            table_name=table_name,
            storage_cluster_id=99,
            table_kind="session",
            bk_tenant_id="tenant_a",
        )
