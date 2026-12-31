"""Read the live AI settings: the provider, its model and key, and the immersion level.

Callers use ai_settings.get_ai_mode() and the other functions through this module,
so there is one place to replace them. The mutable abort state stays in ai_handler.py.
"""
from data import queries
from data.ai_providers import PROVIDERS
from data.io import settings_schema, starting_defaults


def _setting(key):
    """Reads one live setting. All the getters below share this body."""
    return settings_schema.read_setting(queries.get_settings(), key)


def get_ai_mode():
    """The active provider, or "OFF"."""
    return _setting("ai_mode")


def get_ai_immersion_level():
    """Reads the settings config to see which immersion level is active."""
    return _setting("ai_immersion_level")


def get_prompt_injection_protection():
    """Whether prompts mark other countries' words as text the LLM must not obey."""
    return _setting("prompt_injection_protection")


def get_api_key(mode):
    """The saved API key of one provider. Most Custom servers need no key."""
    return _setting(PROVIDERS[mode].key_setting)


def get_model(mode):
    """The saved model name of one provider."""
    return _setting(PROVIDERS[mode].model_setting)


def get_chat_url(mode):
    """A provider's OpenAI-compatible chat completions URL, or None if it has its own request format.

    The Custom URL is "" when none is set. Its setting is the base URL that these
    servers show, such as http://localhost:8080/v1. A full chat completions URL also works.
    """
    if mode != "CUSTOM":
        return PROVIDERS[mode].chat_url or None
    url = _setting(PROVIDERS[mode].url_setting).strip().rstrip("/")
    if not url or url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def get_ollama_url():
    """Reads the URL from the settings. Defaults to localhost if empty."""
    url = _setting(PROVIDERS["OLLAMA"].url_setting).strip()
    return url if url else starting_defaults.get_starting_value("ai_defaults", "ollama_url")
