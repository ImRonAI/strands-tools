# pyright: strict
"""CMS Coverage MCP server: the CMS Coverage API (Medicare Coverage Database) as MCP tools.

Built the way the FastMCP OpenAPI docs show
(https://gofastmcp.com/docs/integrations/openapi.md): an HTTP client for the API
configured with the API's Bearer license token auth and timeout, plus the OpenAPI
spec in this folder.

The API host is `https://api.coverage.cms.gov`. The older `https://api.cms.gov/mcd`
host no longer resolves. Per `coverageapi.json` (`security: [{"BearerAuth": []}]`),
protected `/v1/data/lcd*` endpoints require the 1-hour Bearer license token issued
by `GET /v1/metadata/license-agreement`.
"""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path

import httpx2
from fastmcp import FastMCP

LICENSE_AGREEMENT_PATH = "/v1/metadata/license-agreement"


class CmsLicenseBearerAuth(httpx2.Auth):
    """Attach and refresh the CMS Coverage API license Bearer token via HTTPX Auth."""

    requires_response_body = True

    def __init__(self) -> None:
        self._token: str | None = None

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        if request.url.path == LICENSE_AGREEMENT_PATH:
            yield request
            return

        if self._token is None:
            token_resp = yield httpx2.Request(
                "GET",
                request.url.copy_with(path=LICENSE_AGREEMENT_PATH, query=None),
            )
            self._token = str(token_resp.json()["data"][0]["Token"])

        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request

        if response.status_code == 401:
            token_resp = yield httpx2.Request(
                "GET",
                request.url.copy_with(path=LICENSE_AGREEMENT_PATH, query=None),
            )
            self._token = str(token_resp.json()["data"][0]["Token"])
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request


client = httpx2.AsyncClient(
    base_url="https://api.coverage.cms.gov",
    auth=CmsLicenseBearerAuth(),
    timeout=30.0,
)
openapi_spec = json.loads((Path(__file__).parent / "coverageapi.json").read_text(encoding="utf-8"))

# The live API does not follow the spec's response types everywhere (for example `is_lab`
# is declared a string and returned as a number), so responses are passed through as they are.
mcp = FastMCP.from_openapi(
    openapi_spec=openapi_spec,
    client=client,
    name="CMS Coverage",
    validate_output=False,
)

if __name__ == "__main__":
    mcp.run(show_banner=False)
