"""Minimal offline Django settings inheriting bkmonitor defaults with SQLite in-memory DB."""

import os
import sys
from pathlib import Path

_BKMONITOR_DIR = Path(__file__).resolve().parents[2]
for _extra in (
    str(_BKMONITOR_DIR / "packages"),
    str(_BKMONITOR_DIR),
    str(_BKMONITOR_DIR.parent),
    str(_BKMONITOR_DIR.parent / "bk-monitor-base" / "src"),
):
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

    def ready(self):
        from core.drf_resource.management.root import ResourceShortcut, resource

        resource.iam = ResourceShortcut("monitor_web.iam")


# Import the graph and Trace resources without production AppConfig.ready() side effects.
class OfflineBaseAppConfig(AppConfig):
    name = "bk_monitor_base"


class OfflineMonitorAppConfig(AppConfig):
    name = "monitor"


class OfflineFtaAppConfig(AppConfig):
    name = "fta_web"


class OfflineEbpfAppConfig(AppConfig):
    name = "apm_ebpf"


INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "blueapps.account",
    "ai_whale.tests.offline_settings.OfflineBkmonitorAppConfig",
    "ai_whale.tests.offline_settings.OfflineMetadataAppConfig",
    "ai_whale.tests.offline_settings.OfflineApmAppConfig",
    "ai_whale.tests.offline_settings.OfflineApmWebAppConfig",
    "rum_web",
    "ai_whale.tests.offline_settings.OfflineMonitorWebAppConfig",
    "ai_whale.tests.offline_settings.OfflineBaseAppConfig",
    "ai_whale.tests.offline_settings.OfflineMonitorAppConfig",
    "ai_whale.tests.offline_settings.OfflineFtaAppConfig",
    "ai_whale.tests.offline_settings.OfflineEbpfAppConfig",
    "ai_whale",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

CACHES = {
    "space": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "ai-whale-offline-spaces",
    },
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

MAX_AVAILABLE_DURATION_LIMIT = 180000
ENABLE_MULTI_TENANT_MODE = False
SKIP_IAM_PERMISSION_CHECK = True
AI_AGENT_BACKEND = "hermes"
AI_AGENT_STREAM_PROTOCOL = "agui"
AIDEV_AGENT_APP_CODE = "bk-monitor-whale"
BK_MONITOR_HOST = "https://monitor.example.com/monitor"
