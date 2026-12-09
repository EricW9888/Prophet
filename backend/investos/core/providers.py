from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

LLMConnectionProvider = Literal[
    "openai_compatible",
    "nvidia_nim",
    "gemini",
    "codex_cli",
    "claude_code",
    "ollama",
    "ollama_cloud",
    "zai",
]


class StructuredGenerationError(ValueError):
    """A contract failure with diagnostic metadata, never generated content."""

    def __init__(
        self,
        kind: str,
        *,
        finish_reason=None,
        content_chars=None,
        completion_tokens=None,
        reasoning_tokens=None,
        max_tokens=None,
    ):
        self.diagnostic = {"kind": kind}
        if finish_reason in {"stop", "length", "tool_calls", "content_filter"}:
            self.diagnostic["finish_reason"] = finish_reason
        for name, value in dict(
            content_chars=content_chars,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
            max_tokens=max_tokens,
        ).items():
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                self.diagnostic[name] = value
        super().__init__(f"Structured generation failed: {self.diagnostic}")


@dataclass(frozen=True)
class LLMProviderCapability:
    provider: str
    label: str
    is_local: bool
    requires_api_key: bool
    accepts_model: bool
    accepts_base_url: bool
    supports_streaming: bool
    structured_output_mode: str = "json_schema"
    default_model: str = ""
    default_base_url: str = ""
    default_vision_model: str = ""
    max_vision_images: int = 4
    supports_images: bool = False
    connection_only: bool = False
    # The provider's own error codes that only a person can fix (no balance,
    # a model outside the plan, an expired plan). Some providers send these
    # with HTTP 429, which otherwise means "retry shortly".
    needs_person_error_codes: frozenset[str] = frozenset()

    def public_dict(self) -> dict[str, object]:
        return {
            "provider": self.provider,
            "label": self.label,
            "is_local": self.is_local,
            "requires_api_key": self.requires_api_key,
            "accepts_model": self.accepts_model,
            "accepts_base_url": self.accepts_base_url,
            "supports_streaming": self.supports_streaming,
            "structured_output_mode": self.structured_output_mode,
            "default_model": self.default_model,
            "default_base_url": self.default_base_url,
            "default_vision_model": self.default_vision_model,
            "supports_images": self.supports_images,
        }


@dataclass(frozen=True)
class LLMModelCapability:
    """Request-level protocol features documented for a hosted model family."""

    provider: str
    model_prefixes: tuple[str, ...]
    structured_request_options: tuple[tuple[str, Any], ...] = ()

    def matches(self, provider: str, model: str | None) -> bool:
        normalized_model = str(model or "").strip().lower()
        return self.provider == normalize_llm_provider(provider) and any(
            normalized_model.startswith(prefix) for prefix in self.model_prefixes
        )


LLM_PROVIDER_CAPABILITIES: dict[str, LLMProviderCapability] = {
    "nvidia_nim": LLMProviderCapability(
        provider="nvidia_nim",
        label="NVIDIA NIM (Cloud)",
        is_local=False,
        requires_api_key=True,
        accepts_model=True,
        accepts_base_url=True,
        supports_streaming=True,
        structured_output_mode="json_object",
        default_model="nvidia/nemotron-3-ultra-550b-a55b",
        default_vision_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        supports_images=True,
        default_base_url="https://integrate.api.nvidia.com/v1",
    ),
    "codex_cli": LLMProviderCapability(
        provider="codex_cli",
        label="Codex CLI",
        is_local=False,
        requires_api_key=False,
        accepts_model=False,
        accepts_base_url=False,
        supports_streaming=False,
    ),
    "claude_code": LLMProviderCapability(
        provider="claude_code",
        label="Claude Code (command line)",
        # The command line runs here; the model runs at Anthropic.
        is_local=False,
        requires_api_key=False,
        accepts_model=True,
        accepts_base_url=False,
        supports_streaming=False,
    ),
    "ollama": LLMProviderCapability(
        provider="ollama",
        label="Ollama (Local)",
        is_local=True,
        requires_api_key=False,
        accepts_model=True,
        accepts_base_url=True,
        supports_streaming=True,
        default_base_url="http://localhost:11434",
    ),
    "ollama_cloud": LLMProviderCapability(
        provider="ollama_cloud",
        label="Ollama Cloud",
        is_local=False,
        requires_api_key=True,
        accepts_model=True,
        accepts_base_url=False,
        supports_streaming=True,
        structured_output_mode="prompt_json",
        default_base_url="https://ollama.com/v1",
        connection_only=True,
    ),
    # Z.ai's general API follows OpenAI's chat format at this address. Its
    # reference lists only "text" and "json_object" reply formats, the latter
    # for GLM-5.x models alone, so the schema goes in the prompt for every
    # model (docs.z.ai/api-reference/llm/chat-completion, read 2026-12-08).
    # A GLM Coding Plan key is a separate product with its own address and is
    # limited to the tools Z.ai supports.
    "zai": LLMProviderCapability(
        provider="zai",
        label="Z.ai (GLM)",
        is_local=False,
        requires_api_key=True,
        accepts_model=True,
        accepts_base_url=False,
        supports_streaming=True,
        structured_output_mode="prompt_json",
        default_base_url="https://api.z.ai/api/paas/v4",
        connection_only=True,
        # docs.z.ai/api-reference/api-code, read 2026-12-08, all under HTTP
        # 429: 1113 "Insufficient balance or no resource package. Please
        # recharge."; 1309 plan expired; 1311 plan does not include the
        # model; 1313 fair-use restriction, "please submit a request"; 1314
        # enterprise package expired; 1315 key limited to another product.
        # Codes that reset at a stated time (1308, 1310, 1316-1321) and 1305
        # "temporarily overloaded" clear by themselves and keep the backoff.
        needs_person_error_codes=frozenset(
            {"1113", "1309", "1311", "1313", "1314", "1315"}
        ),
    ),
}


LLM_MODEL_CAPABILITIES: tuple[LLMModelCapability, ...] = (
    LLMModelCapability(
        provider="ollama",
        model_prefixes=("qwen3:", "qwen3.5:"),
        structured_request_options=(("think", False),),
    ),
    # Z.ai's GLM models think before answering unless told not to
    # (docs.z.ai/guides/capabilities/thinking-mode, read 2026-12-08). On the
    # document reader's request, glm-4.5-flash answered in 92 s with thinking
    # off and had not answered after 400 s with it on. GLM-5.4, GLM-5.3 and
    # GLM-5.3-Flash always think; for them the documented lever is the effort,
    # whose lowest level they accept is "low". Listed first: "glm-5" would
    # otherwise match them too.
    LLMModelCapability(
        provider="zai",
        model_prefixes=("glm-5.4", "glm-5.3"),
        structured_request_options=(("reasoning_effort", "low"),),
    ),
    LLMModelCapability(
        provider="zai",
        model_prefixes=("glm-4.5", "glm-4.6", "glm-4.7", "glm-5"),
        structured_request_options=(("thinking", {"type": "disabled"}),),
    ),
    # NVIDIA serves GLM-5.3-Flash at its highest effort unless the request
    # says otherwise: "Thinking budget is controlled by `reasoning_effort`,
    # which accepts `low`, `high`, or `max` and defaults to `max`"
    # (build.nvidia.com/z-ai/glm-5-3-flash, read 2026-12-09). The same model
    # through Z.ai already gets "low" above.
    LLMModelCapability(
        provider="nvidia_nim",
        model_prefixes=("z-ai/glm-5.3-flash",),
        structured_request_options=(("reasoning_effort", "low"),),
    ),
    LLMModelCapability(
        provider="nvidia_nim",
        model_prefixes=("nvidia/nemotron-3-ultra-",),
        structured_request_options=(
            (
                "chat_template_kwargs",
                {"enable_thinking": False, "force_nonempty_content": True},
            ),
        ),
    ),
    LLMModelCapability(
        provider="nvidia_nim",
        model_prefixes=("nvidia/nemotron-3-", "nvidia/nemotron-3.5-super-vl-"),
        structured_request_options=(
            ("chat_template_kwargs", {"enable_thinking": False}),
        ),
    ),
)


def is_loopback_url(url: str | None) -> bool:
    """An address on this computer. A model server there (llama.cpp's server,
    LM Studio, vLLM, Ollama's OpenAI endpoint) is a local model whatever
    program runs it, and usually has no key."""
    import ipaddress
    from urllib.parse import urlsplit

    host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def connection_is_local(connection) -> bool:
    """A model running on this computer: an Ollama connection, or an
    OpenAI-compatible one whose address is on this computer."""
    provider = normalize_llm_provider(getattr(connection, "provider", None))
    if provider == "ollama":
        return True
    return provider == "openai_compatible" and is_loopback_url(
        getattr(connection, "base_url", "")
    )


def endpoint_needs_key(base_url: str | None) -> bool:
    """A hosted service needs a key; a server on this computer may have none."""
    return not is_loopback_url(base_url)


def normalize_llm_provider(provider: str | None) -> str:
    return str(provider or "").strip().lower().replace("-", "_")


def llm_provider_capability(provider: str | None) -> LLMProviderCapability | None:
    return LLM_PROVIDER_CAPABILITIES.get(normalize_llm_provider(provider))


def llm_structured_request_options(
    provider: str | None, model: str | None
) -> dict[str, Any]:
    """Return only model-family options known to be accepted by the provider API."""

    for capability in LLM_MODEL_CAPABILITIES:
        if capability.matches(normalize_llm_provider(provider), model):
            return dict(capability.structured_request_options)
    return {}


def selectable_llm_providers(*, allow_local: bool) -> list[LLMProviderCapability]:
    return [
        capability
        for capability in LLM_PROVIDER_CAPABILITIES.values()
        if not capability.connection_only and (allow_local or not capability.is_local)
    ]
