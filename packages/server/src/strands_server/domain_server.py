# pyright: strict
"""Serve one domain's MCP server space over stdio: `python -m strands_server.domain_server <domain>`.

The server is the domain's own CodeMode server, so a client gets that domain's
meta tools (`get_tags`, `search`, `get_schema`, `execute`) with full access to
the domain's MCP proxies, `skill://` resources, and configured session model.
A domain orchestrator connects to it through the harness's `mcp_servers` option
(https://strandsagents.com/docs/user-guide/harness/configure/mcp-servers/index.md).
"""

from __future__ import annotations

from collections.abc import Callable
import os
import sys

from dotenv import load_dotenv
from strands.models.litellm import LiteLLMModel
from strands.models.model import Model
from strands.models.openai import OpenAIModel

from strands_server.catalog_loader import register_codemode_gateway
from strands_server.domain_registry import is_valid_domain
from strands_server.operations import OperationsComposition


DEFAULT_NIM_MODEL_ID = "minimaxai/minimax-m3.1-flash"
DEFAULT_NIM_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_NIM_MAX_TOKENS = 68000


def build_nim_openai_model(
    *,
    api_key: str,
    model_id: str = DEFAULT_NIM_MODEL_ID,
    base_url: str = DEFAULT_NIM_BASE_URL,
) -> OpenAIModel:
    """Build a native Strands `OpenAIModel` targeting NVIDIA NIM's OpenAI-compatible API."""
    clean_model_id = model_id.removeprefix("nvidia_nim/")
    params: dict[str, object] = {"max_tokens": DEFAULT_NIM_MAX_TOKENS}
    effort = os.environ.get("STRANDS_REASONING_EFFORT", "").strip()
    if effort:
        params["extra_body"] = {"reasoning_effort": effort}
    return OpenAIModel(
        client_args={
            "api_key": api_key,
            "base_url": base_url,
        },
        model_id=clean_model_id,
        params=params,
    )


def default_model_factory_from_env() -> Callable[[], Model] | None:
    """Return a native Strands `Model` factory from environment configuration (NVIDIA NIM OpenAI-compatible by default)."""
    explicit_provider = os.environ.get("STRANDS_PROVIDER", "").strip().lower()
    explicit_model_id = os.environ.get("STRANDS_MODEL_ID", "").strip()
    api_base = os.environ.get("STRANDS_MODEL_API_BASE", "").strip()
    nim_key = (os.environ.get("NVIDIA_NIM_API_KEY") or "").strip()

    if explicit_model_id:
        is_nim = (
            explicit_provider in ("openai", "nvidia_nim", "nim")
            or explicit_model_id.startswith("nvidia_nim/")
            or "integrate.api.nvidia.com" in api_base
        )
        if is_nim and nim_key and (
            explicit_model_id.startswith("nvidia_nim/")
            or "integrate.api.nvidia.com" in api_base
            or explicit_provider in ("nvidia_nim", "nim")
            or (explicit_provider == "openai" and not os.environ.get("OPENAI_API_KEY"))
        ):
            resolved_base = api_base or DEFAULT_NIM_BASE_URL
            return lambda: build_nim_openai_model(
                api_key=nim_key,
                model_id=explicit_model_id,
                base_url=resolved_base,
            )
        if explicit_provider == "openai":
            openai_key = (os.environ.get("OPENAI_API_KEY") or nim_key).strip()
            client_args: dict[str, object] = {}
            if openai_key:
                client_args["api_key"] = openai_key
            if api_base:
                client_args["base_url"] = api_base
            return lambda: OpenAIModel(client_args=dict(client_args), model_id=explicit_model_id)

        provider_prefix = explicit_model_id.partition("/")[0]
        key_by_prefix = {
            "mistral": os.environ.get("MISTRAL_API_KEY"),
            "gemini": os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"),
            "xai": os.environ.get("XAI_API_KEY"),
            "openai": os.environ.get("OPENAI_API_KEY"),
            "anthropic": os.environ.get("ANTHROPIC_API_KEY"),
        }
        api_key = key_by_prefix.get(provider_prefix)
        litellm_client_args: dict[str, object] = {}
        if api_key:
            litellm_client_args["api_key"] = api_key
        if api_base:
            litellm_client_args["api_base"] = api_base
        if litellm_client_args:
            return lambda: LiteLLMModel(client_args=dict(litellm_client_args), model_id=explicit_model_id)
        return lambda: LiteLLMModel(model_id=explicit_model_id)

    if nim_key:
        return lambda: build_nim_openai_model(api_key=nim_key)
    mistral_key = os.environ.get("MISTRAL_API_KEY")
    if mistral_key:
        return lambda: LiteLLMModel(client_args={"api_key": mistral_key}, model_id="mistral/deepseek-v4-1-flash-1017")
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        return lambda: LiteLLMModel(client_args={"api_key": gemini_key}, model_id="gemini/gemini-3.5-flash-lite")
    xai_key = os.environ.get("XAI_API_KEY")
    if xai_key:
        return lambda: LiteLLMModel(client_args={"api_key": xai_key}, model_id="xai/grok-3-mini")
    return None


def main() -> None:
    load_dotenv()
    domain = sys.argv[1] if len(sys.argv) > 1 else ""
    if not is_valid_domain(domain):
        raise SystemExit(f"Unknown domain {domain!r}. Usage: python -m strands_server.domain_server <domain>")
    composition = OperationsComposition(
        inventory_db_path=os.environ.get("STRANDS_INVENTORY_DB_PATH") or None,
        load_mcp_proxies=True,
        attach_skill_providers=True,
        model_factory=default_model_factory_from_env(),
    )
    cm_server = composition.get_domain_codemode_server(domain)
    # Lock the default CodeMode fallback strictly to this single domain so no subagent
    # or worker thread inside `domain_server <domain>` can ever discover tools outside it.
    register_codemode_gateway(cm_server, cm_server, is_default=True)
    cm_server.run(show_banner=False)


if __name__ == "__main__":
    main()
