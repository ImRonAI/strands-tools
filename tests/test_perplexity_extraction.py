# pyright: strict
"""Perplexity lives in `Perp MCP Server/`, not in the active server or tool tree."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_perplexity_extracted_to_perp_mcp_server_directory() -> None:
    perp_dir = REPO_ROOT / "Perp MCP Server"
    if perp_dir.exists():
        assert perp_dir.is_dir()
        assert (perp_dir / "strands_perplexity" / "mcp.py").is_file()
        assert (perp_dir / "strands_perplexity" / "agent.py").is_file()
        assert (perp_dir / "tests" / "test_strands_perplexity.py").is_file()
        assert (perp_dir / "openapi_specs" / "agenticResearch.yml").is_file()

    # Must no longer live in active src/tools or src/openapi_specs
    assert not (REPO_ROOT / "src" / "tools" / "strands_perplexity").exists()
    assert not (REPO_ROOT / "src" / "openapi_specs").exists()
    assert not (REPO_ROOT / "tests" / "test_strands_perplexity.py").exists()

    server_py = (REPO_ROOT / "packages" / "server" / "src" / "strands_server" / "server.py").read_text(
        encoding="utf-8"
    )
    assert "strands_perplexity" not in server_py
    assert "build_perplexity_server" not in server_py
