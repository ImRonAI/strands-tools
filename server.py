# pyright: strict
"""Root FastMCP Server entrypoint for `fastmcp run fastmcp.json`, `fastmcp run server.py`, and Uvicorn.

Exposes:
- `mcp` (and aliases `server`, `app`) — the FastMCP 4.1.0 server instance
- `http_app` — the Streamable HTTP ASGI application with native SEP-1699 `EventStore`
- `create_server` / `build_http_app` / `main`
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
for _rel in ("src/tools", "src", "packages/server/src", "packages/client/src"):
    _path_str = str(REPO_ROOT / _rel)
    if _path_str not in sys.path:
        sys.path.insert(0, _path_str)

from fastmcp import FastMCP  # noqa: E402
from fastmcp.server.http import StarletteWithLifespan  # noqa: E402
from strands_server.__main__ import build_http_app, create_server, main  # noqa: E402

mcp: FastMCP = create_server()
server: FastMCP = mcp
app: FastMCP = mcp
http_app: StarletteWithLifespan = build_http_app(mcp)

__all__ = ["app", "build_http_app", "create_server", "http_app", "main", "mcp", "server"]

if __name__ == "__main__":
    main()
