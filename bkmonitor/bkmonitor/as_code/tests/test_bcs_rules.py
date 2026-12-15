import json

import pytest
from rest_framework.exceptions import ValidationError

from bkmonitor.as_code import bcs, parse
from bkmonitor.middlewares import authentication
from bkmonitor.models import ApiAuthToken, StrategyActionConfigRelation, StrategyModel, UserGroup
from bkmonitor.models.as_code import AsCodeImportTask
from bkmonitor.strategy.new_strategy import Strategy
from monitor_web.as_code.resources import ImportConfigFileResource, ImportConfigResource
from monitor_web.as_code.views import AsCodeViewSet

pytestmark = pytest.mark.django_db(databases="__all__")

BIZ = 2
PATH = "example/sample.yaml"


@pytest.fixture(autouse=True)
def setup_rules(monkeypatch):
    monkeypatch.setattr(parse, "_load_cmdb_target_mappings", lambda biz: ({}, {}, {}, {}))
    UserGroup.objects.create(bk_biz_id=BIZ, name="team")


def rules(threshold=1, enabled=True):
    return {
        "rule/" + PATH: json.dumps(
            {
                "name": "sample",
                "enabled": enabled,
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


def test_unchanged_legacy_rule_is_bound_even_when_hash_matches():
    import_rules(rules())
    original = managed()
    StrategyModel.objects.filter(pk=original.pk).update(bcs_rule_key=None, is_enabled=False)
    import_rules(rules())
    assert managed().pk == original.pk
    assert not managed().is_enabled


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


def test_ordinary_import_cannot_overwrite_platform_rule():
    import_rules(rules())
    with pytest.raises(ValidationError):
        parse.import_code_config(BIZ, "other", rules(2), overwrite=True)
    assert managed().app == "bcs"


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
