"""The LLM providers of the AI. Settings, requests, and the Settings screen read this table.

To add a provider, add its row here and the default values of its settings to
data/json/starting_defaults.json. A provider without a chat_url also needs its
own request function in map_logic/ai/ai_handler.py.
"""

from typing import NamedTuple


class Provider(NamedTuple):
    #: The name that the player sees.
    label: str
    key_setting: str
    model_setting: str
    #: The setting of an address that the player enters.
    url_setting: str = ""
    #: The address of an OpenAI-compatible chat completions endpoint.
    chat_url: str = ""

    @property
    def setting_names(self):
        return tuple(name for name in (self.url_setting, self.key_setting, self.model_setting) if name)


#: In the order of the Settings screen. The keys are the saved values of ai_mode.
PROVIDERS = {
    "OLLAMA": Provider("Ollama", "", "ollama_model", url_setting="ollama_base_url"),
    "GEMINI": Provider("Gemini", "gemini_api_key", "gemini_model"),
    "CHATGPT": Provider("ChatGPT", "chatgpt_api_key", "chatgpt_model", chat_url="https://api.openai.com/v1/chat/completions"),
    "CLAUDE": Provider("Claude", "claude_api_key", "claude_model"),
    "DEEPSEEK": Provider("DeepSeek", "deepseek_api_key", "deepseek_model", chat_url="https://api.deepseek.com/chat/completions"),
    # Moonshot AI is the company; Kimi is the model line they ship under that API host.
    "KIMI": Provider("Kimi", "kimi_api_key", "kimi_model", chat_url="https://api.moonshot.ai/v1/chat/completions"),
    "OPENROUTER": Provider("OpenRouter", "openrouter_api_key", "openrouter_model", chat_url="https://openrouter.ai/api/v1/chat/completions"),
    "CUSTOM": Provider("Custom", "custom_api_key", "custom_model", url_setting="custom_base_url"),
}

#: Providers that usually run one local model.
LOCAL_PROVIDERS = ("OLLAMA", "CUSTOM")
