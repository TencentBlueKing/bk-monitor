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


RULE = {"scope_name": "test", "metric_name": "duration", "buckets": [0.5, 1]}
APP = {"bk_biz_id": 1, "app_name": "test_rpc"}
CONFIG = {**APP, "config_level": "app_level", "config_key": APP["app_name"], "type": ConfigTypes.SDK_REMOTE_CONFIG}
SERVICE = {**CONFIG, "config_level": "service_level", "config_key": "order.server"}


def sdk_config(*rules):
    return {"rpc": {"histogram_buckets": list(rules)}}


@pytest.mark.parametrize(
    "rules",
    [
        [{"metric_name": "rpc_server_handled_seconds", "buckets": [1]}],
        [{"monitor_name": "test", "metric_name": "duration", "buckets": [1]}],
        [{"scope_name": "test", "buckets": [1]}],
        [dict(RULE, scope_name=" ")],
        [dict(RULE, metric_name="duration_bucket ")],
        [RULE, dict(RULE, scope_name=" test ")],
        [dict(RULE, scope_name=str(i)) for i in range(51)],
        [dict(RULE, extra=True)],
    ],
)
def test_invalid_rules(rules):
    with pytest.raises(ValidationError):
        SDKRemoteConfig.model_validate(sdk_config(*rules))


@pytest.mark.parametrize("bounds", [[], [0], [True], ["1"], [1, 1], [2, 1], [float("inf")], list(range(1, 52))])
def test_invalid_buckets(bounds):
    with pytest.raises(ValidationError):
        SDKRemoteConfig.model_validate(sdk_config(dict(RULE, buckets=bounds)))


@pytest.mark.django_db(databases=["default", "monitor_api"])
class TestSDKAdmin:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.app = ApmApplication.objects.create(**APP)
        self.form = admin.site._registry[NormalTypeValueConfig].get_form(None)

    def save(self, scope, config, instance=None):
        form = self.form({**scope, "value": json.dumps(config)}, instance=instance)
        assert form.is_valid(), form.errors
        return form.save()

    def test_invalid_config(self):
        data = {**CONFIG, "value": json.dumps(sdk_config(RULE))}
        for invalid in ({"config_level": "instance_level"}, {"config_key": "other"}, {"bk_biz_id": 2}, {"value": "[]"}):
            assert not self.form({**data, **invalid}).is_valid()
        assert not self.form({**data, **SERVICE, "config_key": " "}).is_valid()
        form = self.form({**CONFIG, "value": json.dumps(sdk_config(dict(RULE, buckets=[1, True])))})
        assert "rpc.histogram_buckets.0.buckets.1" in form.errors["value"][0]
        NormalTypeValueConfig.objects.create(**CONFIG, value="{")
        assert not self.form(data).is_valid()
        assert "sdk_remote_config" not in ApplicationConfig(self.app).application_config

    @pytest.mark.parametrize("cached", [False, True])
    def test_publish(self, cached):
        def snapshot():
            return ApplicationConfig(self.app, ApmConfigCache() if cached else None).application_config

        service = self.save(SERVICE, sdk_config(dict(RULE, scope_name=" test ")))
        context = snapshot()
        assert "sdk_remote_config" not in context
        assert context["service_configs"] == [{"unique_key": "order.server", "sdk_remote_config": sdk_config(RULE)}]

        default = sdk_config(
            {"scope_name": "default", "metric_name": "rpc_server_handled_seconds", "buckets": [1, 2, 5]},
            RULE,
            dict(RULE, scope_name="other"),
        )
        app = self.save(CONFIG, default)
        service = self.save(SERVICE, sdk_config(), service)
        context = snapshot()
        assert context["sdk_remote_config"] == default
        assert context["service_configs"] == [{"unique_key": "order.server", "sdk_remote_config": sdk_config()}]
        service.delete()
        context = snapshot()
        assert "service_configs" not in context
        assert context["sdk_remote_config"] == default
        app.delete()
        assert "sdk_remote_config" not in snapshot()

    def test_processor_override_preserves_remote_config(self):
        self.save(SERVICE, sdk_config(RULE))
        sampler = {"name": "sampler/random", "type": "random", "sampling_percentage": 10}
        key = ConfigTypes.ALL_SERVICE_CONFIG
        self.save(
            {**SERVICE, "type": key, "config_key": key}, [{"service_name": "order.server", "sampler_config": sampler}]
        )
        context = ApplicationConfig(self.app, ApmConfigCache()).application_config
        assert context["service_configs"] == [
            {"unique_key": "order.server", "sampler_config": sampler, "sdk_remote_config": sdk_config(RULE)}
        ]
