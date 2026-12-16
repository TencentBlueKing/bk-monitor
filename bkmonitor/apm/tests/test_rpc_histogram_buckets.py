"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json

import pytest
from django.contrib import admin
from pydantic import ValidationError

from apm.constants import ConfigTypes
from apm.core.application_config import ApmConfigCache, ApplicationConfig
from apm.core.sdk_config import SDKRemoteConfig
from apm.models import ApmApplication, NormalTypeValueConfig


def sdk_config(rules):
    return {"rpc": {"histogram_buckets": rules}}


RULE = {"monitor_name": "test", "metric_name": "duration", "buckets": [0.5, 1]}
CONFIG = {
    "bk_biz_id": 1,
    "app_name": "test_rpc",
    "config_level": NormalTypeValueConfig.APP_LEVEL,
    "config_key": "test_rpc",
    "type": ConfigTypes.SDK_REMOTE_CONFIG,
    "value": json.dumps(sdk_config([RULE])),
}


@pytest.mark.parametrize(
    "rules",
    [
        {},
        [None],
        [{"metric_name": "unknown", "buckets": [1]}],
        [dict(RULE, extra=True)],
        [{}],
        [RULE, dict(RULE, monitor_name=" test ")],
        [dict(RULE, monitor_name=str(i)) for i in range(51)],
        [dict(RULE, monitor_name=" ")],
        [dict(RULE, metric_name=1)],
        [dict(RULE, metric_name="x" * 256)],
        [dict(RULE, metric_name="duration_bucket ")],
    ],
)
def test_invalid_rules(rules):
    with pytest.raises(ValidationError):
        SDKRemoteConfig.model_validate_json(json.dumps(sdk_config(rules)))


@pytest.mark.parametrize(
    "buckets",
    [
        [],
        [0],
        [-1],
        [True],
        ["1"],
        [1, 1],
        [2**53, 2**53 + 1],
        [2, 1],
        [float("nan")],
        [float("inf")],
        list(range(1, 52)),
    ],
)
def test_invalid_buckets(buckets):
    with pytest.raises(ValidationError):
        SDKRemoteConfig.model_validate_json(json.dumps(sdk_config([dict(RULE, buckets=buckets)])))


def test_exact_pairs_and_limits():
    rules = [dict(RULE, monitor_name=str(i), metric_name="x" * 255, buckets=list(range(1, 51))) for i in range(50)]
    rules[0] = dict(RULE, monitor_name="1")
    assert SDKRemoteConfig.model_validate(sdk_config(rules)).model_dump() == sdk_config(rules)


@pytest.mark.django_db(databases=["default", "monitor_api"])
class TestSDKAdmin:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.app = ApmApplication.objects.create(bk_biz_id=CONFIG["bk_biz_id"], app_name=CONFIG["app_name"])
        self.form = admin.site._registry[NormalTypeValueConfig].get_form(None)

    @pytest.mark.parametrize(
        "invalid",
        [[], [RULE], {}, {"rpc": {}}, {"rpc": None}, {"rpc": {"other": []}}, {**sdk_config([]), "unknown": {}}],
    )
    def test_reject_invalid_document(self, invalid):
        form = self.form({**CONFIG, "value": json.dumps(invalid)})
        assert not form.is_valid()
        assert "value" in form.errors

    def test_invalid_boundary_path(self):
        form = self.form({**CONFIG, "value": json.dumps(sdk_config([dict(RULE, buckets=[1, True])]))})
        assert not form.is_valid()
        assert "rpc.histogram_buckets.0.buckets.1" in form.errors["value"][0]

    def test_save_and_clear(self):
        obj = None
        for rules, expected in [([dict(RULE, monitor_name=" test ", metric_name="duration ")], [RULE]), ([], [])]:
            form = self.form({**CONFIG, "value": json.dumps(sdk_config(rules))}, instance=obj)
            assert form.is_valid(), form.errors
            obj = form.save()
            obj.refresh_from_db()
            assert json.loads(obj.value) == sdk_config(expected)
            for cache in (None, ApmConfigCache()):
                context = ApplicationConfig(self.app, cache).application_config
                assert context["sdk_remote_config"]["rpc"]["histogram_buckets"] == expected
                other = ApmApplication(bk_biz_id=2, app_name=self.app.app_name)
                assert "sdk_remote_config" not in ApplicationConfig(other, cache).application_config

    def test_other_config_preserves_rpc(self):
        NormalTypeValueConfig.objects.create(**CONFIG)
        form = self.form({**CONFIG, "type": ConfigTypes.CODE_RELABEL_CONFIG, "value": '[{"code": "test"}]'})
        assert form.is_valid(), form.errors
        form.save()
        context = ApplicationConfig(self.app).application_config
        assert context["sdk_remote_config"]["rpc"]["histogram_buckets"] == [RULE]
        assert context["metrics_filter_config"]["code_relabel"] == [{"code": "test"}]

    def test_invalid_config_does_not_break_refresh(self):
        for override in ({"value": "{"}, {"config_level": "instance_level"}, {"config_key": "other"}, {"bk_biz_id": 2}):
            assert not self.form({**CONFIG, **override}).is_valid()
        NormalTypeValueConfig.objects.create(**{**CONFIG, "value": "{"})
        assert not self.form(CONFIG).is_valid()
        assert "sdk_remote_config" not in ApplicationConfig(self.app).application_config

    def test_delete_on_next_refresh(self):
        obj = NormalTypeValueConfig.objects.create(**CONFIG)
        context = ApplicationConfig(self.app, ApmConfigCache()).application_config
        assert context["sdk_remote_config"] == sdk_config([RULE])
        obj.delete()
        assert "sdk_remote_config" not in ApplicationConfig(self.app, ApmConfigCache()).application_config

    def test_service_only_does_not_create_application_or_sibling_config(self):
        service = {**CONFIG, "config_level": NormalTypeValueConfig.SERVICE_LEVEL, "config_key": "order.server"}
        form = self.form(service)
        assert form.is_valid(), form.errors
        saved = form.save()
        for cache in (None, ApmConfigCache()):
            context = ApplicationConfig(self.app, cache).application_config
            assert "sdk_remote_config" not in context
            assert context["service_configs"] == [
                {"unique_key": "order.server", "sdk_remote_config": sdk_config([RULE])}
            ]
        saved.delete()
        for cache in (None, ApmConfigCache()):
            context = ApplicationConfig(self.app, cache).application_config
            assert "service_configs" not in context
            assert "sdk_remote_config" not in context

    def test_config_publish(self):
        builtin = {"metric_name": "rpc_server_handled_seconds", "buckets": [1, 2, 5]}
        form = self.form({**CONFIG, "value": json.dumps(sdk_config([builtin, RULE]))})
        assert form.is_valid(), form.errors
        saved = form.save()
        assert json.loads(saved.value) == sdk_config([builtin, RULE])
        service = {**CONFIG, "config_level": NormalTypeValueConfig.SERVICE_LEVEL, "config_key": "order.server"}
        obj = None
        for rules in ([dict(RULE, buckets=[1, 1.5, 2, 5])], []):
            form = self.form({**service, "value": json.dumps(sdk_config(rules))}, instance=obj)
            assert form.is_valid(), form.errors
            obj = form.save()
            assert not self.form(service).is_valid()
            for cache in (None, ApmConfigCache()):
                context = ApplicationConfig(self.app, cache).application_config
                assert context["sdk_remote_config"] == {"rpc": {"histogram_buckets": [builtin, RULE]}}
                assert context["service_configs"] == [
                    {"unique_key": "order.server", "sdk_remote_config": {"rpc": {"histogram_buckets": rules}}}
                ]
        obj.delete()
        for cache in (None, ApmConfigCache()):
            context = ApplicationConfig(self.app, cache).application_config
            assert "service_configs" not in context
            assert context["sdk_remote_config"]["rpc"]["histogram_buckets"] == [builtin, RULE]

    def test_service_processor_override_preserves_remote_config(self):
        name = "order.server"
        service = {**CONFIG, "config_level": NormalTypeValueConfig.SERVICE_LEVEL}
        NormalTypeValueConfig.objects.create(**{**service, "config_key": name, "value": json.dumps(sdk_config([]))})
        sampler = {"name": "sampler/random", "type": "random", "sampling_percentage": 10}
        NormalTypeValueConfig.objects.create(
            **{
                **service,
                "type": ConfigTypes.ALL_SERVICE_CONFIG,
                "config_key": ConfigTypes.ALL_SERVICE_CONFIG,
                "value": json.dumps([{"service_name": name, "sampler_config": sampler}]),
            }
        )
        for cache in (None, ApmConfigCache()):
            context = ApplicationConfig(self.app, cache).application_config
            assert context["service_configs"] == [
                {"unique_key": name, "sampler_config": sampler, "sdk_remote_config": {"rpc": {"histogram_buckets": []}}}
            ]
