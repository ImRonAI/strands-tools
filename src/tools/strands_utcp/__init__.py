# pyright: strict
"""Universal Tool Calling Protocol (UTCP) integration for Strands Agents SDK.

Provides the native `UtcpToolAdapter` (`ToolProvider`) and `UtcpAgentTool` from
`universal-tool-calling-protocol/strands-utcp`
(https://strandsagents.com/docs/integrations/tools/utcp/index.md).
"""

from __future__ import annotations

from typing import Any

from .utcp_tool_adapter import (
    UtcpAgentTool,
    UtcpToolAdapter,
    UtcpToolAdapterError,
    format_tool_name_for_bedrock,
)

__version__ = "0.1.0"
__all__ = [
    "UtcpAgentTool",
    "UtcpToolAdapter",
    "UtcpToolAdapterError",
    "create_utcp_adapter",
    "format_tool_name_for_bedrock",
]


def create_utcp_adapter(config: dict[str, Any] | None = None, **kwargs: Any) -> UtcpToolAdapter:
    """Create a UTCP tool provider with default settings."""
    return UtcpToolAdapter(config=config, **kwargs)
