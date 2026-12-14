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
from django.core.exceptions import ValidationError

from apm.constants import ConfigTypes
from apm.core.application_config import ApmConfigCache, ApplicationConfig
from apm.models import ApmApplication, NormalTypeValueConfig

RULE = {"monitor_name": "test", "metric_name": "duration", "buckets": [0.5, 1]}
CONFIG = {
    "bk_biz_id": 1,
    "app_name": "test_otp",
    "config_level": NormalTypeValueConfig.APP_LEVEL,
    "config_key": "test_otp",
    "type": ConfigTypes.OTP_HISTOGRAM_BUCKETS,
    "value": json.dumps([RULE]),
}


@pytest.mark.parametrize(
    "rules",
    [
        {},
        [None],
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
        NormalTypeValueConfig.parse_otp_histogram_buckets(json.dumps(rules))


@pytest.mark.parametrize(
    "buckets", [[], [0], [-1], [True], ["1"], [1, 1], [2, 1], [float("nan")], [float("inf")], list(range(1, 52))]
)
def test_invalid_buckets(buckets):
    with pytest.raises(ValidationError):
        NormalTypeValueConfig.parse_otp_histogram_buckets(json.dumps([dict(RULE, buckets=buckets)]))


def test_exact_pairs_and_limits():
    rules = [dict(RULE, monitor_name=str(i), metric_name="x" * 255, buckets=list(range(1, 51))) for i in range(50)]
    rules[0] = dict(RULE, monitor_name="1")
    assert NormalTypeValueConfig.parse_otp_histogram_buckets(json.dumps(rules)) == rules


@pytest.mark.django_db(databases=["default", "monitor_api"])
class TestOtpAdmin:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.app = ApmApplication.objects.create(bk_biz_id=CONFIG["bk_biz_id"], app_name=CONFIG["app_name"])
        self.form = admin.site._registry[NormalTypeValueConfig].get_form(None)

    def test_save_and_clear(self):
        obj = None
        for rules, expected in [([dict(RULE, monitor_name=" test ", metric_name="duration ")], [RULE]), ([], [])]:
            form = self.form({**CONFIG, "value": json.dumps(rules)}, instance=obj)
            assert form.is_valid(), form.errors
            obj = form.save()
            obj.refresh_from_db()
            assert json.loads(obj.value) == expected
            for cache in (None, ApmConfigCache()):
                context = ApplicationConfig(self.app, cache).application_config
                if expected:
                    assert context["otp_histogram_buckets"] == expected
                else:
                    assert "otp_histogram_buckets" not in context
                other = ApmApplication(bk_biz_id=2, app_name=self.app.app_name)
                assert "otp_histogram_buckets" not in ApplicationConfig(other, cache).application_config

    def test_other_config_preserves_otp(self):
        NormalTypeValueConfig.objects.create(**CONFIG)
        form = self.form({**CONFIG, "type": ConfigTypes.CODE_RELABEL_CONFIG, "value": '[{"code": "test"}]'})
        assert form.is_valid(), form.errors
        form.save()
        context = ApplicationConfig(self.app).application_config
        assert context["otp_histogram_buckets"] == [RULE]
        assert context["metrics_filter_config"]["code_relabel"] == [{"code": "test"}]

    def test_invalid_config_does_not_break_refresh(self):
        for override in ({"value": "{"}, {"config_level": "service_level"}, {"config_key": "other"}, {"bk_biz_id": 2}):
            assert not self.form({**CONFIG, **override}).is_valid()
        NormalTypeValueConfig.objects.create(**{**CONFIG, "value": "{"})
        assert not self.form(CONFIG).is_valid()
        assert "otp_histogram_buckets" not in ApplicationConfig(self.app).application_config

    def test_delete_on_next_refresh(self):
        obj = NormalTypeValueConfig.objects.create(**CONFIG)
        assert ApplicationConfig(self.app, ApmConfigCache()).application_config["otp_histogram_buckets"] == [RULE]
        obj.delete()
        assert "otp_histogram_buckets" not in ApplicationConfig(self.app, ApmConfigCache()).application_config
