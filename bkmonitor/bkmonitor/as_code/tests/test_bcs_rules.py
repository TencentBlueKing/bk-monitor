import json
import tarfile

import pytest
import yaml
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections, router
from rest_framework.exceptions import ValidationError

from bkmonitor.as_code import bcs, parse
from bkmonitor.middlewares import authentication
from bkmonitor.models import ApiAuthToken, DetectModel, StrategyActionConfigRelation, StrategyModel, UserGroup
from bkmonitor.models.as_code import AsCodeImportTask
from bkmonitor.models.strategy import ItemModel, StrategyHistoryModel
from bkmonitor.strategy.new_strategy import Strategy
from core.drf_resource.exceptions import CustomException
from core.drf_resource.tasks import run_perform_request
from monitor_web.as_code.resources import (
    ExportAllConfigFileResource,
    ExportConfigFileResource,
    ExportConfigResource,
    ImportConfigFileResource,
    ImportConfigResource,
)
from monitor_web.as_code.views import AsCodeViewSet
from monitor_web.strategies.resources.public import StrategyLabelResource
from monitor_web.strategies.resources.v2 import CloneStrategyV2Resource, UpdatePartialStrategyV2Resource

pytestmark = pytest.mark.django_db(databases="__all__")

BIZ = 2
PATH = "example/sample.yaml"


@pytest.fixture(autouse=True)
def setup_rules(monkeypatch):
    monkeypatch.setattr(parse, "_load_cmdb_target_mappings", lambda biz: ({}, {}, {}, {}))
    UserGroup.objects.create(bk_biz_id=BIZ, name="team")


def rules(threshold=1, enabled=True, labels=None):
    return {
        "rule/" + PATH: json.dumps(
            {
                "name": "sample",
                "enabled": enabled,
                **({"labels": labels} if labels is not None else {}),
                "query": {
                    "data_source": "prometheus",
                    "data_type": "time_series",
                    "expression": "a",
                    "query_configs": [{"metric": "up", "alias": "a", "interval": 60}],
                },
                "detect": {
                    "algorithm": {"fatal": [{"type": "Threshold", "config": f">{threshold}"}]},
                    "trigger": "1/5/5",
                },
                "notice": {"user_groups": ["team"]},
            }
        )
    }


def rule(name, threshold=1):
    return json.dumps({**json.loads(rules(threshold)["rule/" + PATH]), "name": name})


def import_rules(configs, **kwargs):
    assert not parse.import_code_config(BIZ, "bcs", configs, overwrite=True, **kwargs)


def managed():
    return StrategyModel.objects.get(bk_biz_id=BIZ, bcs_rule_key=bcs.rule_key(PATH))


def test_reimport_and_cleanup_keep_business_copy():
    original = StrategyModel.objects.create(bk_biz_id=BIZ, name="sample", app="bcs", path=PATH, is_enabled=False)
    import_rules(rules())
    platform = managed()
    assert platform.id != original.id and platform.name != original.name and platform.is_enabled
    platform.is_enabled = False
    platform.save()
    import_rules(rules(2))
    import_rules(rules(2))
    assert managed().pk == platform.pk
    assert not managed().is_enabled
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == 2
    original.refresh_from_db()
    assert original.name == "sample" and not original.is_enabled and not original.bcs_rule_key
    import_rules({}, incremental=True)
    assert managed().pk == platform.pk
    import_rules({})
    assert not StrategyModel.objects.filter(pk=platform.pk).exists()
    assert StrategyModel.objects.filter(pk=original.pk).exists()


@pytest.mark.parametrize("incremental", [False, True])
def test_unchanged_legacy_rule_is_bound_even_when_hash_matches(incremental):
    import_rules(rules())
    original = managed()
    StrategyModel.objects.filter(pk=original.pk).update(bcs_rule_key=None, is_enabled=False)
    import_rules(rules(), incremental=incremental)
    assert managed().pk == original.pk
    assert not managed().is_enabled


@pytest.mark.parametrize("update_template", [False, True], ids=["same_hash", "history"])
@pytest.mark.parametrize("labels", [["bcs/cluster"], ["/bcs/cluster/"], ["bcs", "bcs/cluster"]])
def test_adopt_legacy_rule_with_normalized_labels(labels, update_template, mocker):
    if update_template:
        task = AsCodeImportTask.objects.create(bk_biz_id=BIZ, params={"app": "bcs"})
    import_rules(rules(labels=labels))
    old = managed()
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None)
    if update_template:
        task.result = str({"result": True, "data": {}, "errors": {}})
        task.save()
        # 旧策略从页面停用后摘要会被清空，接管必须依赖上次导入快照。
        mocker.patch("monitor_web.strategies.resources.v2.get_global_user", return_value="operator")
        UpdatePartialStrategyV2Resource().request(bk_biz_id=BIZ, ids=[old.pk], edit_data={"is_enabled": False})
        old.refresh_from_db()
        assert not old.hash and not old.is_enabled

    threshold = 2 if update_template else 1
    import_rules(rules(threshold, labels=labels))
    platform = managed()
    assert platform.pk == old.pk and platform.is_enabled == old.is_enabled
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == 1
    config = Strategy.from_models([platform])[0].to_dict()
    assert config["labels"] == ["bcs/cluster"]
    assert config["items"][0]["algorithms"][0]["config"][0][0]["threshold"] == threshold


@pytest.mark.parametrize("use_history", [False, True], ids=["same_hash", "history"])
def test_adopt_rule_with_truncated_item_name(use_history):
    # PromQL 默认用完整表达式做监控项名称，保存时只有名称被截断。
    expression = 'up{job="' + "a" * 300 + '"}'
    config = json.loads(rules()["rule/" + PATH])
    config["query"]["query_configs"][0]["metric"] = expression
    configs = {"rule/" + PATH: json.dumps(config)}
    task = AsCodeImportTask.objects.create(bk_biz_id=BIZ, params={"app": "bcs"})
    import_rules(configs)
    task.result = str({"result": True, "data": {}, "errors": {}})
    task.save()
    old = managed()
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None, is_enabled=False)
    if use_history:
        StrategyModel.objects.filter(pk=old.pk).update(hash="")

    import_rules(configs)
    platform = managed()
    assert platform.pk == old.pk and not platform.is_enabled
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == 1
    item = Strategy.from_models([platform])[0].to_dict()["items"][0]
    assert len(item["name"]) < len(expression)
    assert item["query_configs"][0]["promql"] == expression


def test_item_name_normalization_keeps_query_and_name_edits():
    prefix = "a" * 300

    def content(name, query):
        return bcs._business_content({"items": [{"name": name, "query_configs": [{"promql": query}]}]})

    baseline = content(prefix, prefix)
    assert content("changed", prefix) != baseline
    assert content(prefix, prefix + " + 1") != baseline


def test_label_comparison_ignores_order_but_preserves_duplicates():
    raw = {"labels": ["z", "a/b", "/a/b/", "a"]}
    assert bcs._business_content(raw) == bcs._business_content({"labels": ["a/b", "a/b", "z"]})
    assert bcs._business_content(raw) != bcs._business_content({"labels": ["a/b", "z"]})


def test_preserve_actual_label_edit_with_unchanged_hash():
    configs = rules(labels=["bcs", "bcs/cluster"])
    import_rules(configs)
    old = managed()
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None)
    StrategyLabelResource().request(bk_biz_id=BIZ, strategy_id=old.pk, label_name="bcs/clusters")
    import_rules(configs)
    platform = managed()
    assert platform.pk != old.pk
    assert sorted(Strategy.from_models([old])[0].labels) == ["bcs/cluster", "bcs/clusters"]
    assert Strategy.from_models([platform])[0].labels == ["bcs/cluster"]


@pytest.mark.parametrize("enabled, change_signal", [(False, False), (True, False), (False, True)])
def test_notice_signal_order_does_not_fork_rule(enabled, change_signal):
    import_rules(rules())
    old = managed()
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None, is_enabled=enabled)
    notice = StrategyActionConfigRelation.objects.get(strategy_id=old.pk)
    # 不依赖本进程的哈希种子，模拟另一进程写入的不同顺序。
    signals = list(reversed(notice.signal))
    if change_signal:
        signals.append("recovered")
    StrategyActionConfigRelation.objects.filter(pk=notice.pk).update(signal=signals)

    import_rules(rules())
    platform = managed()
    assert (platform.pk != old.pk) == change_signal
    assert platform.is_enabled == (enabled or change_signal)
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == (2 if change_signal else 1)
    notice.refresh_from_db()
    assert notice.signal == signals


@pytest.mark.parametrize("edited", [False, True])
def test_import_snapshot_precedes_reparsed_input_with_same_hash(edited):
    task = AsCodeImportTask.objects.create(bk_biz_id=BIZ, params={"app": "bcs"})
    import_rules(rules())
    old = managed()
    task.result = str({"result": True, "data": {}, "errors": {}})
    task.save()
    # 同一份模板在旧指标目录解析得到不同的监控项名称。业务也可能改成今天解析得到的名称。
    history = StrategyHistoryModel.objects.get(strategy_id=old.pk)
    history.content["items"][0]["name"] = "legacy"
    history.save(update_fields=["content"])
    if not edited:
        ItemModel.objects.filter(strategy_id=old.pk).update(name="legacy")
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None, is_enabled=False)

    import_rules(rules())
    platform = managed()
    assert (platform.pk != old.pk) == edited
    assert platform.is_enabled == edited
    if not edited:
        assert ItemModel.objects.get(strategy_id=old.pk).name == "legacy"


@pytest.mark.parametrize("calendar", [None, "active_calendars", "calendars"])
def test_only_empty_calendar_defaults_are_ignored(calendar):
    import_rules(rules())
    old = managed()
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None, is_enabled=False)
    detect = DetectModel.objects.get(strategy_id=old.pk)
    uptime = detect.trigger_config["uptime"]
    uptime.pop("active_calendars", None)
    uptime.pop("calendars", None)
    if calendar:
        uptime[calendar] = [1]
    detect.save()

    import_rules(rules())
    platform = managed()
    assert (platform.pk != old.pk) == bool(calendar)
    assert platform.is_enabled == bool(calendar)
    detect.refresh_from_db()
    assert detect.trigger_config["uptime"] == uptime


@pytest.mark.parametrize("threshold", [1, 2], ids=["same_hash", "changed_hash"])
def test_migrate_bound_path_and_preserve_switch(settings, threshold):
    settings.BCS_RULE_PATH_MIGRATIONS = {"old/sample.yaml": PATH}
    import_rules({"rule/old/sample.yaml": rules()["rule/" + PATH]})
    old = StrategyModel.objects.get(bk_biz_id=BIZ)
    StrategyModel.objects.filter(pk=old.pk).update(is_enabled=False)
    import_rules(rules(threshold))
    import_rules(rules(threshold))
    platform = managed()
    assert platform.pk == old.pk and platform.path == PATH and not platform.is_enabled
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == 1
    item = Strategy.from_models([platform])[0].to_dict()["items"][0]
    assert item["algorithms"][0]["config"][0][0]["threshold"] == threshold


@pytest.mark.parametrize("case", ["toggle", "edit", "unknown", "incremental"])
def test_migrate_legacy_path_only_after_baseline_check(settings, case):
    app = f"bcs-mr-bcs-cluster-auto-generate-monitor-rule-bcs-cluster-{BIZ}"
    settings.BCS_RULE_PATH_MIGRATIONS = {"legacy.yaml": PATH}
    task = AsCodeImportTask.objects.create(bk_biz_id=BIZ, params={"app": app})
    assert not parse.import_code_config(BIZ, app, {"rule/legacy.yaml": rules()["rule/" + PATH]})
    if case != "unknown":
        task.result = str({"result": True, "data": {}, "errors": {}})
        task.save()
    old = StrategyModel.objects.get(bk_biz_id=BIZ)
    StrategyModel.objects.filter(pk=old.pk).update(is_enabled=False, hash="")
    if case == "edit":
        StrategyLabelResource().request(bk_biz_id=BIZ, strategy_id=old.pk, label_name="custom")
    import_rules(rules(2), incremental=case == "incremental")
    platform = managed()
    if case == "toggle":
        assert platform.pk == old.pk and platform.path == PATH and not platform.is_enabled
    else:
        assert platform.pk != old.pk and platform.is_enabled
        old.refresh_from_db()
        assert not old.bcs_rule_key and not old.is_enabled and old.app == app and old.path == "legacy.yaml"
        if case == "edit":
            assert Strategy.from_models([old])[0].labels == ["custom"]


def test_legacy_path_migration_requires_unique_source_and_destination(settings):
    settings.BCS_RULE_PATH_MIGRATIONS = {"old.yaml": PATH, "other.yaml": PATH}
    old = StrategyModel(app="bcs", path="old.yaml")
    other = StrategyModel(app="bcs", path="other.yaml")
    foreign = StrategyModel(app="custom", path="old.yaml")

    def match(paths, candidates):
        return bcs.match_rules(BIZ, dict.fromkeys(paths), candidates, incremental=False)

    assert match([PATH], [old, foreign]) == {PATH: old}
    assert match([PATH, "old.yaml"], [old]) == {"old.yaml": old}
    assert not match([PATH, "another/old.yaml"], [old])
    assert not match([PATH], [old, other])
    assert not match([PATH], [foreign])


def test_ambiguous_bound_migration_aborts_before_cleanup(settings):
    settings.BCS_RULE_PATH_MIGRATIONS = {"old.yaml": PATH, "other.yaml": PATH}
    import_rules({"rule/" + path: rules()["rule/" + PATH] for path in settings.BCS_RULE_PATH_MIGRATIONS})
    with pytest.raises(ValidationError, match="多条已托管"):
        import_rules(rules())
    assert set(StrategyModel.objects.values_list("path", flat=True)) == set(settings.BCS_RULE_PATH_MIGRATIONS)


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a"), None])
def test_duplicate_basenames_never_claim_flat_rule(order):
    app = f"bcs-mr-bcs-cluster-auto-generate-monitor-rule-bcs-cluster-{BIZ}"
    content = rules()["rule/" + PATH]
    assert not parse.import_code_config(BIZ, app, {"rule/sample.yaml": content})
    original = StrategyModel.objects.get(bk_biz_id=BIZ)
    original.is_enabled = False
    original.save()

    configs = {f"rule/{folder}/sample.yaml": content for folder in ("a", "b")}
    if order:
        for folder in order:
            import_rules({f"rule/{folder}/sample.yaml": content}, incremental=True)
    else:
        import_rules(configs)
    original.refresh_from_db()
    assert original.bcs_rule_key is None and not original.is_enabled and original.app == app
    assert set(StrategyModel.objects.filter(bcs_rule_key__isnull=False).values_list("path", "is_enabled")) == {
        ("a/sample.yaml", True),
        ("b/sample.yaml", True),
    }


@pytest.fixture
def export_context(mocker, monkeypatch, tmp_path):
    # 导出查询使用同一策略库的另一个别名，测试中共用连接才能读到尚未提交的导入结果。
    db = connections[router.db_for_write(StrategyModel)]
    monkeypatch.setattr(connections._connections, "old_monitor_backend", db, raising=False)
    cmdb = mocker.patch("monitor_web.as_code.resources.api", new=mocker.Mock()).cmdb
    cmdb.get_topo_tree.return_value.convert_to_topo_link.return_value = {}
    cmdb.get_dynamic_query.return_value = {"children": []}
    cmdb.search_dynamic_group.return_value = []
    mocker.patch("monitor_web.as_code.resources.export_recording_rules", return_value=[])
    mocker.patch.object(ExportConfigResource, "export_dashboard", return_value=[])
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    mocker.patch("monitor_web.as_code.resources.tempfile").mkdtemp.return_value = str(export_dir)
    mocker.patch("monitor_web.as_code.resources.default_storage").url.return_value = "/export"
    mocker.patch("monitor_web.as_code.resources.send_frontend_report_event")
    return export_dir / "configs.tar.gz"


@pytest.mark.parametrize("platform", [False, True, pytest.param(None, id="legacy-task")])
@pytest.mark.parametrize("archive", [False, True])
def test_full_export_preserves_business_copy(export_context, mocker, platform, archive):
    import_rules(rules())
    StrategyModel.objects.filter(pk=managed().pk).update(bcs_rule_key=None, name="custom")
    import_rules(rules())
    expected = {"custom"} if platform is False else {"custom", managed().name}
    request = mocker.patch("monitor_web.as_code.resources.get_request")
    request.return_value.can_manage_bcs_rules = platform
    exporter = ExportAllConfigFileResource() if archive else ExportConfigResource()
    if platform is None:
        vars(exporter).pop("exclude_managed", None)  # 模拟旧 Web 投递的实例
    request.return_value = None  # 异步执行时没有 Web 请求
    if archive:
        exporter.request(bk_biz_id=BIZ, app="bcs")
        with tarfile.open(export_context) as package:
            names = {
                yaml.safe_load(package.extractfile(member))["name"]
                for member in package.getmembers()
                if member.isfile() and member.name.startswith("configs/rule/")
            }
    else:
        result = exporter.request(
            bk_biz_id=BIZ,
            recording_rule_ids=[],
            notice_group_ids=[],
            action_ids=[],
            assign_group_ids=[],
            dashboard_uids=[],
        )
        names = {yaml.safe_load(value)["name"] for value in result["rule"].values()}
    assert names == expected


def test_full_export_only_managed_rules(export_context):
    import_rules(rules())
    with pytest.raises(ValidationError, match="没有可导出的配置"):
        ExportConfigFileResource().request(bk_biz_id=BIZ, app="bcs")
    assert not export_context.exists()


@pytest.mark.parametrize(
    "archive, extra_name",
    [(True, None), (False, None), (False, "example|sample"), (False, "example|sample-2"), (True, "example|sample-2")],
)
def test_export_after_preserving_edited_rule(archive, extra_name, export_context):
    import_rules(rules())
    original = managed()
    StrategyModel.objects.filter(pk=original.pk).update(bcs_rule_key=None, name="custom", is_enabled=False)
    import_rules(rules())
    platform = managed()
    assert original.pk != platform.pk

    params = {"bk_biz_id": BIZ, "rule_ids": [original.pk, platform.pk], "app": "bcs"}
    expected = {("custom", False), (platform.name, True)}
    if extra_name:
        # 普通策略的名称可以包含 JSON 导出键的分隔符，可能占用原名或备用名。
        [clone_id] = CloneStrategyV2Resource().perform_request({"bk_biz_id": BIZ, "ids": [platform.pk]})
        StrategyModel.objects.filter(pk=clone_id).update(name=extra_name)
        params["rule_ids"].append(clone_id)
        params.pop("app")
        expected.add((extra_name, True))
    if archive:
        ExportConfigFileResource().request(**params)
        with tarfile.open(export_context) as package:
            files = {
                member.name.removeprefix("configs/rule/"): yaml.safe_load(package.extractfile(member))
                for member in package.getmembers()
                if member.isfile()
            }
    else:
        result = ExportConfigResource().request(
            **params, recording_rule_ids=[], notice_group_ids=[], action_ids=[], assign_group_ids=[], dashboard_uids=[]
        )
        files = {key: yaml.safe_load(value) for key, value in result["rule"].items()}
    assert len(files) == len(expected)
    assert files[PATH if archive else "example|sample.yaml"]["name"] == platform.name
    assert {(config["name"], config.get("enabled", True)) for config in files.values()} == expected
    if extra_name == "example|sample-2":
        assert files["example|sample-2.yaml"]["name"] == extra_name
        assert files["example/sample-2.yaml" if archive else "example|sample-3.yaml"]["name"] == "custom"
    original.refresh_from_db()
    assert original.path == PATH and original.app == "bcs" and not original.bcs_rule_key


def test_archive_reserves_existing_names_after_flattening():
    configs = [
        {"id": 1, "path": "a/b/sample.yaml"},
        {"id": 2, "path": "a-b/sample.yaml"},
        {"id": 3, "path": "a-b/sample-2.yaml"},
    ]

    def paths(flatten):
        entries = ExportConfigResource._rule_export_paths(configs, lock_filename=False, flatten_folders=flatten)
        return {config["id"]: f"{folder}/{name}" for folder, name, config in entries}

    assert paths(False) == {config["id"]: config["path"] for config in configs}
    expected = {1: "a-b/sample.yaml", 2: "a-b/sample-3.yaml", 3: "a-b/sample-2.yaml"}
    assert paths(True) == expected
    configs.reverse()
    assert paths(True) == expected


@pytest.mark.parametrize("changed", [False, True])
def test_old_import_snapshot_distinguishes_toggle_from_edit(changed):
    app = f"bcs-mr-bcs-cluster-auto-generate-monitor-rule-bcs-cluster-{BIZ}"
    task = AsCodeImportTask.objects.create(bk_biz_id=BIZ, params={"app": app})
    configs = {"rule/sample.yaml": rules()["rule/" + PATH]}
    assert not parse.import_code_config(BIZ, app, configs, incremental=True)
    task.result = str({"result": True, "data": {}, "errors": {}})
    task.save()
    original = StrategyModel.objects.get(bk_biz_id=BIZ)
    original.is_enabled = False
    original.hash = ""
    if changed:
        original.name = "custom"
    original.save()
    import_rules(rules(3))
    platform = managed()
    assert (platform.pk != original.pk) == changed
    assert platform.is_enabled == changed
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == (2 if changed else 1)
    if changed:
        original.refresh_from_db()
        assert not original.bcs_rule_key and original.name == "custom" and not original.is_enabled
    config = Strategy.from_models([platform])[0].to_dict()
    assert config["is_bcs_managed"] and not config["edit_allowed"]
    assert config["items"][0]["algorithms"][0]["config"][0][0]["threshold"] == 3


@pytest.mark.parametrize("overwrite", [True, False])
@pytest.mark.parametrize("name", ["sample", "SAMPLE", "sample "], ids=["same", "case", "trailing_space"])
def test_platform_name_conflicts_are_reported_before_any_rule_is_written(mocker, name, overwrite):
    mocker.patch("monitor_web.as_code.resources.send_frontend_report_event")
    import_rules({**rules(), "rule/second.yaml": rule("second")})
    assert not parse.import_code_config(BIZ, "other", {"rule/own.yaml": rule("own"), "rule/stale.yaml": rule("stale")})

    def stored(**filters):
        return list(StrategyModel.objects.filter(**filters).order_by("id").values())

    def import_ordinary(configs):
        return ImportConfigResource().request(bk_biz_id=BIZ, app="other", configs=configs, overwrite=overwrite)

    before, histories = stored(), StrategyHistoryModel.objects.count()
    configs = {
        "rule/first.yaml": rule("first"),
        "rule/team/conflict.yaml": rule(name),
        # 已有的普通策略改名，与另一条内置策略重名。
        "rule/own.yaml": rule("second"),
        "rule/last.yaml": rule("last"),
    }
    result = import_ordinary(configs)
    assert not result["result"]
    assert set(result["errors"]) == {"team/conflict.yaml", "own.yaml"}
    assert f"({name})" in result["errors"]["team/conflict.yaml"]
    assert "(second)" in result["errors"]["own.yaml"]
    assert stored() == before and StrategyHistoryModel.objects.count() == histories

    # 按提示改名后整批导入，配置里没有的旧策略照常清理，内置策略始终不变。
    configs.update({"rule/team/conflict.yaml": rule("renamed"), "rule/own.yaml": rule("own", 2)})
    assert import_ordinary(configs)["result"]
    assert {row["name"] for row in stored(app="other")} == {"first", "renamed", "own", "last"}
    assert stored(app="bcs") == [row for row in before if row["app"] == "bcs"]


def test_platform_name_conflicts_are_reported_with_other_rule_errors():
    import_rules(rules())
    configs = {"rule/broken.yaml": json.dumps({"name": "broken"}), "rule/conflict.yaml": rule("sample")}
    assert set(parse.import_code_config(BIZ, "other", configs)) == {"broken.yaml", "conflict.yaml"}


def test_unchanged_rule_sharing_a_platform_name_is_still_skipped():
    configs = {"rule/own.yaml": rule("sample")}
    assert not parse.import_code_config(BIZ, "other", configs)
    import_rules(rules())
    # 两边同时导入可能留下同名策略。普通配置没有改动时不写库，不能因此报错。
    StrategyModel.objects.filter(pk=managed().pk).update(name="sample")
    assert not parse.import_code_config(BIZ, "other", configs, overwrite=True)


def test_ordinary_import_still_takes_over_other_groups():
    import_rules(rules())
    # 每个业务各有一份内置策略，其他业务的同名策略不算冲突。
    StrategyModel.objects.create(bk_biz_id=BIZ + 1, name="shared", app="bcs", bcs_rule_key=bcs.rule_key(PATH))
    assert not parse.import_code_config(BIZ, "team_a", {"rule/a.yaml": rule("shared")})
    shared = StrategyModel.objects.get(bk_biz_id=BIZ, name="shared")
    assert not parse.import_code_config(BIZ, "team_b", {"rule/b.yaml": rule("shared", 2)}, overwrite=True)
    shared.refresh_from_db()
    assert (shared.app, shared.path) == ("team_b", "b.yaml")


def test_request_cannot_opt_in_by_uploading_a_flag():
    with pytest.raises(ValidationError, match="BCS"):
        ImportConfigResource().validate_request_data(
            {"bk_biz_id": BIZ, "app": "bcs", "configs": rules(), "can_manage_bcs_rules": True}
        )


@pytest.mark.parametrize(
    ("namespace", "params", "allowed"),
    [
        ("biz#all", {}, True),
        (f"biz#{BIZ}", {"manage_bcs_rules": True}, True),
        (f"biz#{BIZ}", {}, False),
    ],
)
def test_platform_import_permission(rf, mocker, namespace, params, allowed):
    record = ApiAuthToken(type="as_code", namespaces=[namespace], params=params)
    mocker.patch.object(ApiAuthToken.objects, "get", return_value=record)
    mocker.patch.object(authentication, "get_backend_username", return_value="system")
    mocker.patch.object(authentication.auth, "authenticate")
    mocker.patch.object(authentication.auth, "login")
    request = rf.post("/", HTTP_AUTHORIZATION=f"Bearer {record.token}")
    request.biz_id = BIZ
    middleware = authentication.ApiTokenAuthenticationMiddleware(lambda request: None)
    assert middleware.api_token_auth(request, mocker.Mock(cls=AsCodeViewSet)) is None
    mocker.patch("monitor_web.as_code.resources.get_request", return_value=request)
    data = {"bk_biz_id": BIZ, "app": "bcs", "configs": rules()}
    if allowed:
        assert ImportConfigResource().validate_request_data(data)["app"] == "bcs"
    else:
        with pytest.raises(ValidationError, match="BCS"):
            ImportConfigResource().validate_request_data(data)


def test_notice_group_edit_with_stale_hash_is_never_overwritten():
    import_rules(rules())
    old = managed()
    other = UserGroup.objects.create(bk_biz_id=BIZ, name="other")
    # 模拟旧批量编辑，只改告警组，未清理策略原始摘要。
    StrategyModel.objects.filter(pk=old.pk).update(bcs_rule_key=None)
    StrategyActionConfigRelation.objects.filter(strategy_id=old.pk).update(user_groups=[other.pk])
    import_rules(rules())
    import_rules(rules())
    assert managed().pk != old.pk
    assert StrategyActionConfigRelation.objects.get(strategy_id=old.pk).user_groups == [other.pk]
    assert StrategyModel.objects.filter(bk_biz_id=BIZ).count() == 2


def test_failed_batch_can_be_retried_without_orphan_strategies(monkeypatch):
    configs = {**rules(), "rule/second.yaml": rules()["rule/" + PATH]}
    save = Strategy.save

    def fail_second(strategy, **kwargs):
        if strategy.name != "sample":
            raise ValidationError("failed second rule")
        save(strategy, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Strategy, "save", fail_second)
        with pytest.raises(ValidationError, match="failed second rule"):
            import_rules(configs)
    assert not StrategyModel.objects.filter(bk_biz_id=BIZ).exists()
    import_rules(configs)
    import_rules(configs)
    assert set(StrategyModel.objects.filter(bk_biz_id=BIZ).values_list("bcs_rule_key", flat=True)) == {
        bcs.rule_key(PATH),
        bcs.rule_key("second.yaml"),
    }


def test_old_queued_archive_keeps_ordinary_import_without_platform_permission(mocker):
    importer = ImportConfigFileResource()
    # 旧 Web 序列化的实例不包含权限字段。
    del importer.can_manage_bcs_rules
    mocker.patch("monitor_web.as_code.resources.send_frontend_report_event")
    assert importer.import_config(BIZ, "as_code", True, rules())["result"]
    assert StrategyModel.objects.get(bk_biz_id=BIZ).bcs_rule_key is None
    with pytest.raises(ValidationError, match="BCS"):
        importer.validate_request_data({"bk_biz_id": BIZ, "app": "bcs", "file": SimpleUploadedFile("a.zip", b"x")})


@pytest.mark.parametrize("resource", [ImportConfigResource, ImportConfigFileResource])
def test_only_platform_tasks_require_a_managed_import_worker(mocker, resource):
    send = mocker.patch("core.drf_resource.base.run_perform_request.apply_async")
    mocker.patch("core.drf_resource.base.get_request_username", return_value="operator")
    mocker.patch("core.drf_resource.base.get_request_tenant_id", return_value="system")
    importer = resource()
    importer.delay({"bk_biz_id": BIZ})
    assert "kwargs" not in send.call_args.kwargs
    data = {"bk_biz_id": BIZ, "app": " bcs ", "can_manage_bcs_rules": True}
    with pytest.raises(ValidationError, match="BCS"):
        importer.delay(data)
    send.assert_called_once()

    importer.can_manage_bcs_rules = True
    importer.delay(data)
    options = send.call_args.kwargs
    assert options["kwargs"] == {"required_resource_version": 2}
    mocker.patch.object(resource, "async_version", 1)
    perform = mocker.patch.object(importer, "perform_request")
    with pytest.raises(CustomException, match="worker"):
        run_perform_request.run(*options["args"], **options["kwargs"])
    perform.assert_not_called()


def test_platform_file_import_keeps_server_side_permission_in_worker(mocker):
    get_request = mocker.patch("monitor_web.as_code.resources.get_request")
    get_request.return_value.can_manage_bcs_rules = True
    importer = ImportConfigFileResource()
    get_request.return_value = None
    mocker.patch("monitor_web.as_code.resources.send_frontend_report_event")
    result = importer.import_config(BIZ, "bcs", True, rules(enabled=False))
    assert result["result"]
    assert not managed().is_enabled


def test_ordinary_same_name_is_not_adopted():
    existing = StrategyModel.objects.create(bk_biz_id=BIZ, name="sample", app="other", path=PATH)
    import_rules(rules())
    assert managed().pk != existing.pk
    existing.refresh_from_db()
    assert existing.app == "other" and existing.bcs_rule_key is None
