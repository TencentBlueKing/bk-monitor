"""Minimal offline Django settings inheriting bkmonitor defaults with SQLite in-memory DB."""

import os
import sys
from pathlib import Path

_BKMONITOR_DIR = Path(__file__).resolve().parents[2]
for _extra in (str(_BKMONITOR_DIR / "packages"), str(_BKMONITOR_DIR), str(_BKMONITOR_DIR.parent)):
    if _extra not in sys.path:
        sys.path.insert(0, _extra)

os.environ.setdefault("BK_PAAS_HOST", "https://paas.example.com")
os.environ.setdefault("APP_ID", "bk_monitorv3")
os.environ.setdefault("APP_TOKEN", "offline-test-token")
os.environ.setdefault("BKPAAS_MAJOR_VERSION", "3")
os.environ.setdefault("BKAPP_DEPLOY_PLATFORM", "open")

from config.default import *  # noqa: F401, F403

DEBUG = False
SECRET_KEY = "synthetic-ai-whale-offline-test-key"
USE_DJANGO_CACHE_REDIS = False

from django.apps import AppConfig


class OfflineBkmonitorAppConfig(AppConfig):
    name = "bkmonitor"
    label = "bkmonitor"


class OfflineMetadataAppConfig(AppConfig):
    name = "metadata"
    label = "metadata"


class OfflineApmAppConfig(AppConfig):
    name = "apm"
    label = "apm"


class OfflineApmWebAppConfig(AppConfig):
    name = "apm_web"
    label = "apm_web"


class OfflineMonitorWebAppConfig(AppConfig):
    name = "monitor_web"
    label = "monitor_web"


INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "blueapps.account",
    "ai_whale.tests.offline_settings.OfflineBkmonitorAppConfig",
    "ai_whale.tests.offline_settings.OfflineMetadataAppConfig",
    "ai_whale.tests.offline_settings.OfflineApmAppConfig",
    "ai_whale.tests.offline_settings.OfflineApmWebAppConfig",
    "ai_whale.tests.offline_settings.OfflineMonitorWebAppConfig",
    "ai_whale",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "ai-whale-offline-tests",
    },
    "login_db": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "ai-whale-offline-login-db",
    },
    "locmem": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "ai-whale-offline-locmem",
    },
    "db": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "ai-whale-offline-db",
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"null": {"class": "logging.NullHandler"}},
    "root": {"handlers": ["null"], "level": "WARNING"},
}

ENABLE_MULTI_TENANT_MODE = False
SKIP_IAM_PERMISSION_CHECK = True
AI_AGENT_BACKEND = "hermes"
AI_AGENT_STREAM_PROTOCOL = "agui"
AIDEV_AGENT_APP_CODE = "bk-monitor-whale"
AI_WHALE_ANYWHERE_ENABLED = True
AI_WHALE_ANYWHERE_PILOT_USERS = {"system": ["alice", "bob"]}
AI_WHALE_ANYWHERE_WEB_BASE_URL = "https://monitor.example.com/monitor"
AI_WHALE_ANYWHERE_RATE_LIMIT_ENABLED = True
AI_WHALE_ANYWHERE_RATE_LIMIT_PER_MINUTE = 60
AI_WHALE_ANYWHERE_DUTY_TIMEOUT_SECONDS = 5.0
AI_WHALE_ANYWHERE_EVIDENCE_TIMEOUT_SECONDS = 5.0
AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION = False
