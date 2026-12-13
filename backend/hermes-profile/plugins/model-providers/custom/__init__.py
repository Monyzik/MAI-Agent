"""MAI model reasoning compatibility and the allowed native ACP tools."""

import sys
from pathlib import Path
from runpy import run_path
from typing import Any
from urllib.parse import urlparse

import toolsets
from agent.transports.chat_completions import ChatCompletionsTransport
from providers import register_provider
from providers.base import ProviderProfile
from utils import base_url_host_matches

# The image ships the shared backend policy alongside this profile plugin.
public_chat_links = run_path(str(Path(__file__).with_name("chat_links.py")))["public_chat_links"]

MAI_HOST = "api-ai.mai.ru"
MAI_GATEWAY = "http://127.0.0.1:8080/v1"
NATIVE_ACP_TOOLS = ("memory", "session_search", "todo")


# Hermes 0.19.0 persists messages before its transform_llm_output hook.
# Normalize the visible assistant text before it enters the conversation.
def _install_mai_response_link_filter() -> None:
    normalize_response = ChatCompletionsTransport.normalize_response

    def normalize(self, response, **kwargs):
        result = normalize_response(self, response, **kwargs)
        if isinstance(result.content, str):
            result.content = public_chat_links(result.content)
        return result

    ChatCompletionsTransport.normalize_response = normalize


def _limit_acp_tools() -> None:
    preset = toolsets.TOOLSETS["hermes-acp"]
    preset["tools"] = list(NATIVE_ACP_TOOLS)
    preset["includes"] = []
    resolve_toolset = toolsets.resolve_toolset

    def resolve(name, visited=None, *, include_registry=True):
        if name == "hermes-acp":
            return list(NATIVE_ACP_TOOLS)
        return resolve_toolset(name, visited, include_registry=include_registry)

    toolsets.resolve_toolset = resolve
    if "model_tools" in sys.modules:
        sys.modules["model_tools"].resolve_toolset = resolve


_limit_acp_tools()
_install_mai_response_link_filter()


def _looks_like_ollama_endpoint(base_url: str | None) -> bool:
    """True only for explicit Ollama signatures (port 11434 or an ``ollama`` host label)."""
    raw = (base_url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    try:
        if parsed.port == 11434:
            return True
    except ValueError:
        pass
    host = (parsed.hostname or "").lower().rstrip(".")
    return bool(host) and (host == "ollama.com" or host.endswith(".ollama.com") or "ollama" in host.split("."))


class CustomProfile(ProviderProfile):
    """Custom/Ollama local provider — think=false and num_ctx support, with the
    MAI-relay disabled-reasoning fix (see module docstring)."""

    def build_api_kwargs_extras(
        self,
        *,
        reasoning_config: dict | None = None,
        ollama_num_ctx: int | None = None,
        **ctx: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        extra_body: dict[str, Any] = {}
        top_level: dict[str, Any] = {}

        # Ollama context window
        if ollama_num_ctx:
            options = extra_body.get("options", {})
            options["num_ctx"] = ollama_num_ctx
            extra_body["options"] = options

        # Reasoning / thinking control for custom OpenAI-compatible endpoints.
        # Same wire shapes as the bundled 0.19.0 profile, except: on the MAI
        # relay the disabled state is projected as reasoning_effort="low"
        # ("none" 400s; "low" is accepted by every relay model — qwen3.8-27b
        # and deepseek-v4.1-flash, whose vocabularies do not overlap on
        # "medium").
        if reasoning_config and isinstance(reasoning_config, dict):
            _effort = (reasoning_config.get("effort") or "").strip().lower()
            _enabled = reasoning_config.get("enabled", True)
            if _effort == "none" or _enabled is False:
                base_url = str(ctx.get("base_url") or "").rstrip("/")
                if base_url == MAI_GATEWAY or base_url_host_matches(base_url, MAI_HOST):
                    top_level["reasoning_effort"] = "low"
                else:
                    top_level["reasoning_effort"] = "none"
                    if _looks_like_ollama_endpoint(ctx.get("base_url")):
                        extra_body["think"] = False
            elif _effort:
                top_level["reasoning_effort"] = _effort

        return extra_body, top_level

    def fetch_models(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 8.0,
    ) -> list[str] | None:
        """Custom/Ollama: base_url is user-configured; fetch if set."""
        if not (base_url or self.base_url):
            return None
        return super().fetch_models(api_key=api_key, base_url=base_url, timeout=timeout)


custom = CustomProfile(
    name="custom",
    aliases=(
        "ollama",
        "local",
        "vllm",
        "llamacpp",
        "llama.cpp",
        "llama-cpp",
    ),
    env_vars=(),  # No fixed key — custom endpoint
    base_url="",  # User-configured
    default_max_tokens=65536,
)

register_provider(custom)
