"""Utilities for loading model providers in strands_tools."""

import importlib
import json
import os
import pathlib
from typing import Any

from botocore.config import Config
from strands.models import Model

# Default model configuration for Bedrock
DEFAULT_MODEL_CONFIG = {
    "model_id": os.getenv("STRANDS_MODEL_ID", "global.anthropic.claude-sonnet-5-3"),
    "max_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "10000")),
    "boto_client_config": Config(
        read_timeout=int(os.getenv("STRANDS_BOTO_READ_TIMEOUT", "900")),
        connect_timeout=int(os.getenv("STRANDS_BOTO_CONNECT_TIMEOUT", "900")),
        retries=dict(
            max_attempts=int(os.getenv("STRANDS_BOTO_MAX_ATTEMPTS", "3")),
            mode="adaptive",
        ),
    ),
    "additional_request_fields": {},
    "cache_tools": os.getenv("STRANDS_CACHE_TOOLS", "default"),
    "cache_prompt": os.getenv("STRANDS_CACHE_PROMPT", "default"),
}

# Parse additional request fields if provided
ADDITIONAL_REQUEST_FIELDS = os.getenv("STRANDS_ADDITIONAL_REQUEST_FIELDS", "{}")
if ADDITIONAL_REQUEST_FIELDS != "{}":
    try:
        DEFAULT_MODEL_CONFIG["additional_request_fields"] = json.loads(ADDITIONAL_REQUEST_FIELDS)
    except json.JSONDecodeError:
        pass

# Add anthropic beta features if specified
ANTHROPIC_BETA_FEATURES = os.getenv("STRANDS_ANTHROPIC_BETA", "")
if len(ANTHROPIC_BETA_FEATURES) > 0:
    DEFAULT_MODEL_CONFIG["additional_request_fields"]["anthropic_beta"] = ANTHROPIC_BETA_FEATURES.split(",")

# Add thinking configuration if specified
THINKING_TYPE = os.getenv("STRANDS_THINKING_TYPE", "")
BUDGET_TOKENS = os.getenv("STRANDS_BUDGET_TOKENS", "")
if THINKING_TYPE:
    thinking_config = {"type": THINKING_TYPE}
    if BUDGET_TOKENS:
        thinking_config["budget_tokens"] = int(BUDGET_TOKENS)
    DEFAULT_MODEL_CONFIG["additional_request_fields"]["thinking"] = thinking_config


def load_path(name: str) -> pathlib.Path:
    """Locate the model provider module file path.

    First search "$CWD/.models". If the module file is not found, fall back to the built-in models directory.

    Args:
        name: Name of the model provider (e.g., bedrock).

    Returns:
        The file path to the model provider module.

    Raises:
        ImportError: If the model provider module cannot be found.
    """
    path = pathlib.Path.cwd() / ".models" / f"{name}.py"
    if not path.exists():
        path = pathlib.Path(__file__).parent / ".." / "models" / f"{name}.py"

    if not path.exists():
        raise ImportError(f"model_provider=<{name}> | does not exist")

    return path


def load_config(config: str) -> dict[str, Any]:
    """Load model configuration from a JSON string or file.

    Args:
        config: A JSON string or path to a JSON file containing model configuration.
            If empty string or '{}', the default config is used.

    Returns:
        The parsed configuration.
    """
    if not config or config == "{}":
        return DEFAULT_MODEL_CONFIG

    if config.endswith(".json"):
        with open(config) as fp:
            return json.load(fp)

    return json.loads(config)


def load_model(path: pathlib.Path, config: dict[str, Any]) -> Model:
    """Dynamically load and instantiate a model provider from a Python module.

    Imports the module at the specified path and calls its 'instance' function
    with the provided configuration to create a model instance.

    Args:
        path: Path to the Python module containing the model provider implementation.
        config: Configuration to pass to the model provider's instance function.

    Returns:
        An instantiated model provider.
    """
    spec = importlib.util.spec_from_file_location(path.stem, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.instance(**config)


def _detect_default_provider() -> str:
    """Detect the default provider from configured API keys in os.environ."""
    if os.getenv("STRANDS_PROVIDER"):
        return str(os.getenv("STRANDS_PROVIDER"))
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    if os.getenv("XAI_API_KEY"):
        return "xai"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    if os.getenv("GROQ_API_KEY"):
        return "groq"
    if os.getenv("MISTRAL_API_KEY"):
        return "mistral"
    if os.getenv("WRITER_API_KEY"):
        return "writer"
    if os.getenv("LITELLM_API_KEY"):
        return "litellm"
    if os.getenv("OLLAMA_API_KEY") or os.getenv("OLLAMA_HOST"):
        return "ollama"
    return "bedrock"


def create_model(provider: str = None, config: dict[str, Any] = None) -> Model:
    """Create model based on provider configuration.

    Args:
        provider: Model provider name. If None, uses STRANDS_PROVIDER env var or auto-detects from configured API keys.
        config: Model configuration dict. If None, uses environment-based config.

    Returns:
        Configured model instance.
    """
    if provider is None or provider == "env":
        provider = _detect_default_provider()

    if config is None:
        config = get_provider_config(provider)

    if provider in ("gemini", "google"):
        from strands.models.gemini_interactions import GeminiInteractionsModel

        model_id = str(config.get("model_id") or os.getenv("STRANDS_MODEL_ID", "gemini-4-argon"))
        api_key = config.get("api_key") or (config.get("client_args") or {}).get("api_key")
        client_args = {"api_key": api_key} if api_key else None
        params = config.get("params") or config.get("generation_config")
        gemini_tools = config.get("gemini_tools") or config.get("tools") or config.get("builtin_tools")
        kwargs: dict[str, Any] = {"model_id": model_id}
        if client_args:
            kwargs["client_args"] = client_args
        if params:
            kwargs["params"] = params
        if gemini_tools:
            kwargs["gemini_tools"] = gemini_tools
        return GeminiInteractionsModel(**kwargs)

    if provider == "xai":
        from strands.models.openai_responses import OpenAIResponsesModel
        from strands_harness.models import DEFAULT_XAI_TOOLS, normalize_xai_tools

        model_id = str(config.get("model_id") or os.getenv("XAI_MODEL_ID") or os.getenv("STRANDS_MODEL_ID", "grok-4.7"))
        raw_client_args = dict(config.get("client_args") or {})
        raw_client_args.setdefault("base_url", os.getenv("XAI_BASE_URL", "https://api.x.ai/v1"))
        api_key = config.get("api_key") or raw_client_args.get("api_key") or os.getenv("XAI_API_KEY")
        if api_key:
            raw_client_args["api_key"] = api_key
        params = dict(config.get("params") or {})
        params.setdefault("reasoning", {"effort": str(config.get("effort") or "high")})
        raw_xai_tools = config.get("xai_tools") or params.get("tools")
        params["tools"] = (
            normalize_xai_tools(raw_xai_tools)
            if raw_xai_tools is not None
            else [dict(t) for t in DEFAULT_XAI_TOOLS]
        )
        return OpenAIResponsesModel(client_args=raw_client_args, model_id=model_id, params=params)

    if provider == "groq":
        from strands.models.openai_responses import OpenAIResponsesModel

        model_id = str(
            config.get("model_id")
            or os.getenv("GROQ_MODEL_ID")
            or os.getenv("STRANDS_MODEL_ID", "qwen/qwen3.8-27b")
        )
        raw_client_args = dict(config.get("client_args") or {})
        raw_client_args.setdefault("base_url", os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"))
        api_key = config.get("api_key") or raw_client_args.get("api_key") or os.getenv("GROQ_API_KEY")
        if api_key:
            raw_client_args["api_key"] = api_key
        params = dict(config.get("params") or {})
        if params:
            return OpenAIResponsesModel(client_args=raw_client_args, model_id=model_id, params=params)
        return OpenAIResponsesModel(client_args=raw_client_args, model_id=model_id)

    if provider == "mistral":
        from strands.models.mistral import MistralModel

        model_id = str(
            config.get("model_id")
            or os.getenv("MISTRAL_MODEL_ID")
            or os.getenv("STRANDS_MODEL_ID", "zai-glm-5-3-flash")
        )
        api_key = config.get("api_key") or (config.get("client_args") or {}).get("api_key") or os.getenv("MISTRAL_API_KEY")
        return MistralModel(api_key=api_key, model_id=model_id)

    if provider == "bedrock":
        from strands.models.bedrock import BedrockModel

        return BedrockModel(**config)

    elif provider == "anthropic":
        from strands.models.anthropic import AnthropicModel

        return AnthropicModel(**config)

    elif provider == "litellm":
        from strands.models.litellm import LiteLLMModel

        return LiteLLMModel(**config)

    elif provider == "llamaapi":
        from strands.models.llamaapi import LlamaAPIModel

        return LlamaAPIModel(**config)

    elif provider == "ollama":
        from strands.models.ollama import OllamaModel

        return OllamaModel(**config)

    elif provider == "openai":
        from strands.models.openai import OpenAIModel

        return OpenAIModel(**config)

    elif provider == "writer":
        from strands.models.writer import WriterModel

        return WriterModel(**config)

    elif provider == "cohere":
        from strands.models.openai import OpenAIModel

        return OpenAIModel(**config)

    elif provider == "github":
        from strands.models.openai import OpenAIModel

        return OpenAIModel(**config)

    else:
        # Try to load custom model provider
        try:
            path = load_path(provider)
            return load_model(path, config)
        except ImportError:
            raise ValueError(f"Unknown model provider: {provider}") from None


def get_provider_config(provider: str) -> dict[str, Any]:
    """Get configuration for a specific model provider based on environment variables.

    Args:
        provider: Model provider name.

    Returns:
        Configuration dictionary for the provider.
    """
    if provider in ("gemini", "google"):
        return {
            "model_id": os.getenv("STRANDS_MODEL_ID", "gemini-4-argon"),
            "api_key": os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
        }

    if provider == "bedrock":
        return {
            "model_id": os.getenv("STRANDS_MODEL_ID", "global.anthropic.claude-sonnet-5-3"),
            "max_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "10000")),
            "boto_client_config": Config(
                read_timeout=900,
                connect_timeout=900,
                retries={"max_attempts": 3, "mode": "adaptive"},
            ),
            "additional_request_fields": DEFAULT_MODEL_CONFIG["additional_request_fields"],
            "cache_prompt": os.getenv("STRANDS_CACHE_PROMPT", "default"),
            "cache_tools": os.getenv("STRANDS_CACHE_TOOLS", "default"),
        }

    elif provider == "anthropic":
        return {
            "client_args": {
                "api_key": os.getenv("ANTHROPIC_API_KEY"),
            },
            "max_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "10000")),
            "model_id": os.getenv("STRANDS_MODEL_ID", "claude-sonnet-5-5"),
            "params": {
                "temperature": float(os.getenv("STRANDS_TEMPERATURE", "1")),
            },
        }

    elif provider == "litellm":
        client_args = {"api_key": os.getenv("LITELLM_API_KEY")}
        if os.getenv("LITELLM_BASE_URL"):
            client_args["base_url"] = os.getenv("LITELLM_BASE_URL")

        return {
            "client_args": client_args,
            "model_id": os.getenv("STRANDS_MODEL_ID", "claude-sonnet-5-5"),
            "params": {
                "max_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "10000")),
                "temperature": float(os.getenv("STRANDS_TEMPERATURE", "1")),
            },
        }

    elif provider == "llamaapi":
        return {
            "client_args": {
                "api_key": os.getenv("LLAMAAPI_API_KEY"),
            },
            "model_id": os.getenv("STRANDS_MODEL_ID", "Llama-4-Maverick-17B-128E-Instruct-FP8"),
            "params": {
                "max_completion_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "4096")),
                "temperature": float(os.getenv("STRANDS_TEMPERATURE", "1")),
            },
        }

    elif provider == "ollama":
        return {
            "host": os.getenv("OLLAMA_HOST", "http://localhost:11434"),
            "model_id": os.getenv("STRANDS_MODEL_ID", "kimi-k3"),
        }

    elif provider == "openai":
        return {
            "client_args": {"api_key": os.getenv("OPENAI_API_KEY")},
            "model_id": os.getenv("STRANDS_MODEL_ID", "gpt-6.1-sol"),
            "params": {"max_completion_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "10000"))},
        }

    elif provider == "xai":
        return {
            "client_args": {
                "api_key": os.getenv("XAI_API_KEY"),
                "base_url": os.getenv("XAI_BASE_URL", "https://api.x.ai/v1"),
            },
            "model_id": os.getenv("XAI_MODEL_ID", os.getenv("STRANDS_MODEL_ID", "grok-4.7")),
        }

    elif provider == "groq":
        return {
            "client_args": {
                "api_key": os.getenv("GROQ_API_KEY"),
                "base_url": os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            },
            "model_id": os.getenv("GROQ_MODEL_ID", os.getenv("STRANDS_MODEL_ID", "qwen/qwen3.8-27b")),
        }

    elif provider == "mistral":
        return {
            "api_key": os.getenv("MISTRAL_API_KEY"),
            "model_id": os.getenv("MISTRAL_MODEL_ID", os.getenv("STRANDS_MODEL_ID", "zai-glm-5-3-flash")),
        }

    elif provider == "writer":
        return {
            "client_args": {
                "api_key": os.getenv("WRITER_API_KEY"),
            },
            "model_id": os.getenv("STRANDS_MODEL_ID", "palmyra-x6"),
        }

    elif provider == "cohere":
        return {
            "client_args": {
                "api_key": os.getenv("COHERE_API_KEY"),
                "base_url": "https://api.cohere.ai/compatibility/v1",
            },
            "model_id": os.getenv("STRANDS_MODEL_ID", "command-a-03-2025"),
            "params": {"max_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "8000"))},
        }

    elif provider == "github":
        return {
            "client_args": {
                "api_key": os.getenv("PAT_TOKEN", os.getenv("GITHUB_TOKEN")),
                "base_url": "https://models.github.ai/inference",
            },
            "model_id": os.getenv("STRANDS_MODEL_ID", "openai/o4-mini"),
            "params": {"max_tokens": int(os.getenv("STRANDS_MAX_TOKENS", "4000"))},
        }

    else:
        raise ValueError(f"Unknown provider: {provider}")


def get_available_providers() -> list[str]:
    """Get list of available model providers.

    Returns:
        List of available model provider names.
    """
    return [
        "gemini",
        "google",
        "xai",
        "groq",
        "mistral",
        "bedrock",
        "anthropic",
        "litellm",
        "llamaapi",
        "ollama",
        "openai",
        "writer",
        "cohere",
        "github",
    ]


def get_provider_info(provider: str) -> dict[str, Any]:
    """Get information about a specific model provider, including its default model, failover chain, and full model list."""
    from strands_harness.defaults import PROVIDER_DEFAULT_MODELS, PROVIDER_FALLBACK_MODELS, PROVIDER_MODELS

    provider_info = {
        "google": {
            "name": "Google Gemini (Interactions API)",
            "description": "Google Gemini 4 & 3.x models via native Interactions API with capacity failover",
            "default_model": PROVIDER_DEFAULT_MODELS["google"],
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["google"]),
            "models": list(PROVIDER_MODELS["google"]),
            "env_vars": ["GEMINI_API_KEY", "GOOGLE_API_KEY", "STRANDS_MODEL_ID"],
        },
        "gemini": {
            "name": "Google Gemini (Interactions API)",
            "description": "Google Gemini 4 & 3.x models via native Interactions API with capacity failover",
            "default_model": PROVIDER_DEFAULT_MODELS["gemini"],
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["gemini"]),
            "models": list(PROVIDER_MODELS["gemini"]),
            "env_vars": ["GEMINI_API_KEY", "GOOGLE_API_KEY", "STRANDS_MODEL_ID"],
        },
        "openai": {
            "name": "OpenAI (Responses API)",
            "description": "OpenAI GPT-6.1, GPT-6.0, GPT-5.6, GPT-5.5, and GPT-5.4 models",
            "default_model": "gpt-6.1-sol",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["openai"]),
            "models": list(PROVIDER_MODELS["openai"]),
            "env_vars": ["OPENAI_API_KEY", "OPENAI_MODEL_ID", "STRANDS_MODEL_ID", "STRANDS_MAX_TOKENS"],
        },
        "anthropic": {
            "name": "Anthropic",
            "description": "Direct access to Anthropic Claude 5.5, 5.3, 5.1, 5, and 4.8/4.7 models",
            "default_model": "claude-sonnet-5-5",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["anthropic"]),
            "models": list(PROVIDER_MODELS["anthropic"]),
            "env_vars": [
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_MODEL_ID",
                "STRANDS_MODEL_ID",
                "STRANDS_MAX_TOKENS",
                "STRANDS_TEMPERATURE",
            ],
        },
        "xai": {
            "name": "xAI Grok (Responses API)",
            "description": "xAI Grok 4.7, 4.6, 4.5, 4.3, and 4.20 reasoning/multi-agent models",
            "default_model": "grok-4.7",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["xai"]),
            "models": list(PROVIDER_MODELS["xai"]),
            "env_vars": ["XAI_API_KEY", "XAI_MODEL_ID", "XAI_BASE_URL", "STRANDS_MODEL_ID"],
        },
        "groq": {
            "name": "Groq (Responses API)",
            "description": "Groq LPU inference for Qwen 3.8, GPT-OSS, Llama 4, and DeepSeek models",
            "default_model": "qwen/qwen3.8-27b",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["groq"]),
            "models": list(PROVIDER_MODELS["groq"]),
            "env_vars": ["GROQ_API_KEY", "GROQ_MODEL_ID", "GROQ_BASE_URL", "STRANDS_MODEL_ID"],
        },
        "mistral": {
            "name": "Mistral AI",
            "description": "Z.AI GLM-5.3 / 5.2, Mistral Large 4, Medium 3.5, Codestral, and Ministral 3 models",
            "default_model": "zai-glm-5-3-flash",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["mistral"]),
            "models": list(PROVIDER_MODELS["mistral"]),
            "env_vars": ["MISTRAL_API_KEY", "MISTRAL_MODEL_ID", "STRANDS_MODEL_ID"],
        },
        "bedrock": {
            "name": "Amazon Bedrock (Converse API)",
            "description": "Amazon Bedrock Converse models across Anthropic Claude 5, OpenAI GPT-6, Grok, GLM-5, Kimi, Qwen 3, and Nova 2",
            "default_model": "global.anthropic.claude-sonnet-5-3",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["bedrock"]),
            "models": list(PROVIDER_MODELS["bedrock"]),
            "env_vars": [
                "BEDROCK_MODEL_ID",
                "STRANDS_MODEL_ID",
                "STRANDS_MAX_TOKENS",
                "AWS_PROFILE",
                "AWS_REGION",
            ],
        },
        "bedrock-mantle": {
            "name": "Amazon Bedrock Mantle (OpenAI Responses API)",
            "description": "Amazon Bedrock Mantle serving OpenAI GPT-6.1/6.0/5.6, Claude 5.5, Grok 4.6, Kimi, and Qwen 3",
            "default_model": "openai.gpt-6.1-sol",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["bedrock-mantle"]),
            "models": list(PROVIDER_MODELS["bedrock-mantle"]),
            "env_vars": ["BEDROCK_MANTLE_MODEL_ID", "AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION"],
        },
        "ollama": {
            "name": "Ollama",
            "description": "Local and Ollama Cloud model inference (Kimi K3, Qwen 3.8, GLM-5.3, DeepSeek V3.1, GPT-OSS, Llama 4)",
            "default_model": "kimi-k3",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["ollama"]),
            "models": list(PROVIDER_MODELS["ollama"]),
            "env_vars": ["OLLAMA_HOST", "OLLAMA_API_KEY", "OLLAMA_MODEL_ID", "STRANDS_MODEL_ID"],
        },
        "litellm": {
            "name": "LiteLLM",
            "description": "Unified proxy and router interface across Claude 5.5, GPT-6.1, Gemini 4, Grok 4.7, Qwen 3.8, GLM-5.3, and Kimi K3",
            "default_model": "claude-sonnet-5-5",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["litellm"]),
            "models": list(PROVIDER_MODELS["litellm"]),
            "env_vars": [
                "LITELLM_API_KEY",
                "LITELLM_BASE_URL",
                "LITELLM_MODEL_ID",
                "STRANDS_MODEL_ID",
                "STRANDS_MAX_TOKENS",
            ],
        },
        "writer": {
            "name": "Writer",
            "description": "Writer Palmyra X6, X5, X4, and domain-specialized enterprise models",
            "default_model": "palmyra-x6",
            "fallback_models": list(PROVIDER_FALLBACK_MODELS["writer"]),
            "models": list(PROVIDER_MODELS["writer"]),
            "env_vars": ["WRITER_API_KEY", "WRITER_MODEL_ID", "WRITER_BASE_URL", "STRANDS_MODEL_ID", "STRANDS_MAX_TOKENS"],
        },
        "llamaapi": {
            "name": "Llama API",
            "description": "Meta-hosted Llama model API service",
            "default_model": "llama3.1-405b",
            "env_vars": ["LLAMAAPI_API_KEY", "STRANDS_MODEL_ID", "STRANDS_MAX_TOKENS"],
        },
        "cohere": {
            "name": "Cohere",
            "description": "Cohere models",
            "default_model": "command-a-03-2025",
            "env_vars": ["COHERE_API_KEY", "STRANDS_MODEL_ID", "STRANDS_MAX_TOKENS"],
        },
        "github": {
            "name": "GitHub",
            "description": "GitHub's model inference service",
            "default_model": "o4-mini",
            "env_vars": [
                "GITHUB_TOKEN",
                "PAT_TOKEN",
                "STRANDS_MODEL_ID",
                "STRANDS_MAX_TOKENS",
            ],
        },
    }

    return provider_info.get(provider, {"name": provider, "description": "Custom provider"})
