from importlib.util import find_spec

from django.apps import AppConfig
from django.conf import settings


class AiAgentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ai_whale"

    def ready(self):
        if getattr(settings, "AI_AGENT_BACKEND", "aidev") != "hermes":
            return
        if not getattr(settings, "AI_WHALE_GENERATIVE_UI_ENABLED", False):
            return

        from ai_agent.services.hermes_runtime import runtime_available

        if runtime_available() and find_spec("hermes_core.generative_ui") is not None:
            from ai_agent.services.generative_ui import sdk_component_catalog

            sdk_component_catalog()
