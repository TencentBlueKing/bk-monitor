"""Global Settings 注册契约：全部配置定义必须能完成启动时注册持久化。

不依赖数据库和项目服务，可在轻量 PR CI 中运行：
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=bkmonitor:bkmonitor/packages \
bkmonitor/.venv/bin/python -m pytest -p no:cacheprovider --noconftest -c /dev/null -q \
bkmonitor/tests/test_global_config_contract.py
"""

import json
from pathlib import Path

import django
from django.conf import settings

BASE = Path(__file__).resolve().parents[1]
if not settings.configured:
    settings.configure(
        SECRET_KEY="offline",
        INSTALLED_APPS=[],
        DATABASES={},
        USE_I18N=False,
        BASE_DIR=str(BASE),
        APP_CODE="monitor",
        BKAPP_DEPLOY_PLATFORM="bkte",
        RSA_PRIVATE_KEY="",
        TRANSLATE_SNMP_TRAP_DIMENSIONS=False,
        SMS_NOTICE_TEMPLATE_MODE="legacy",
        ENABLE_BMW_ROUTE_REFRESH=False,
        ADMIN_UNIFY_QUERY_TARGETS={},
    )
    django.setup()

from rest_framework.fields import empty

from bkmonitor.define.global_config import (
    ADVANCED_OPTIONS,
    GLOBAL_CONFIGS,
    STANDARD_CONFIGS,
    init_or_update_global_config,
)
from bkmonitor.utils.common_utils import DatetimeEncoder


def all_registered_serializers():
    return list(ADVANCED_OPTIONS.items()) + list(STANDARD_CONFIGS.items())


def registered_serializer(key):
    if key in ADVANCED_OPTIONS:
        return ADVANCED_OPTIONS[key]
    return STANDARD_CONFIGS[key]


def test_registry_covers_all_declared_options():
    assert GLOBAL_CONFIGS
    assert GLOBAL_CONFIGS == list(ADVANCED_OPTIONS.keys()) + list(STANDARD_CONFIGS.keys())
    assert set(GLOBAL_CONFIGS) == set(ADVANCED_OPTIONS) | set(STANDARD_CONFIGS)


def test_every_registered_serializer_is_json_serializable():
    errors = []
    for key, serializer in all_registered_serializers():
        if getattr(serializer, "default", empty) is empty:
            errors.append(f"{key}.default: 缺少显式 default")
            continue
        for name, value in (("default", serializer.default), ("options", serializer._kwargs)):
            try:
                json.dumps(value, cls=DatetimeEncoder)
            except (TypeError, ValueError) as exc:
                errors.append(f"{key}.{name}: {exc}")
    assert not errors, "Global Settings 注册序列化失败：\n" + "\n".join(errors)


def test_init_or_update_global_config_persists_all_registered_keys():
    saved = []

    class FakeGlobalConfig:
        class DoesNotExist(Exception):
            pass

        class objects:
            @staticmethod
            def get(key):
                for config in saved:
                    if config.key == key:
                        return config
                raise FakeGlobalConfig.DoesNotExist

        def __init__(self, **kwargs):
            self.key = kwargs.get("key")
            self.value = kwargs.get("value")
            self.description = kwargs.get("description", "")
            self.data_type = kwargs.get("data_type", "JSON")
            self.options = kwargs.get("options", {})
            self.is_advanced = kwargs.get("is_advanced", False)
            self.is_internal = kwargs.get("is_internal", False)

        def save(self):
            # 与 bkmonitor/utils/db/fields.py 中 JsonField.get_db_prep_value 的序列化方式一致
            json.dumps(self.value, cls=DatetimeEncoder)
            json.dumps(self.options, cls=DatetimeEncoder)
            saved.append(self)

    init_or_update_global_config(FakeGlobalConfig)

    assert {config.key for config in saved} == set(GLOBAL_CONFIGS)
    for config in saved:
        serializer = registered_serializer(config.key)
        assert config.is_internal is True
        assert config.value == serializer.default
        assert config.options == serializer._kwargs
