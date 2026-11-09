# pyright: strict
"""Native FastMCP 4.1.0 client utilities for discovering, inspecting, downloading, and syncing Agent Skills (`skill://`)
and materializing remote `inject_agent` bundles onto a caller's local project pathway safely.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import TypeGuard, cast

from fastmcp.client.client import CallToolResult
from fastmcp.utilities import skills as _fastmcp_skills
from fastmcp.utilities.skills import SkillFile, SkillManifest, SkillSummary

from strands_client.catalog import execute
from strands_client.connection import StrandsConnection

_raw_list_skills: object = getattr(_fastmcp_skills, "list_skills")
_raw_get_skill_manifest: object = getattr(_fastmcp_skills, "get_skill_manifest")
_raw_download_skill: object = getattr(_fastmcp_skills, "download_skill")
_raw_sync_skills: object = getattr(_fastmcp_skills, "sync_skills")

list_skills = cast(
    Callable[[StrandsConnection], Awaitable[list[SkillSummary]]],
    _raw_list_skills,
)
get_skill_manifest = cast(
    Callable[[StrandsConnection, str], Awaitable[SkillManifest]],
    _raw_get_skill_manifest,
)
download_skill = cast(
    Callable[..., Awaitable[Path]],
    _raw_download_skill,
)
sync_skills = cast(
    Callable[..., Awaitable[list[Path]]],
    _raw_sync_skills,
)


def _is_str_mapping(val: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(val, Mapping)


def _is_obj_seq(val: object) -> TypeGuard[Sequence[object]]:
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes))


def _extract_execute_dict(res: CallToolResult) -> dict[str, object]:
    """Extract the dictionary payload returned from an `execute` tool call."""
    sc: object = res.structured_content
    if _is_str_mapping(sc):
        inner = sc.get("result")
        if _is_str_mapping(inner):
            return {str(k): v for k, v in inner.items()}
        return {str(k): v for k, v in sc.items()}
    for block in res.content:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text.strip().startswith("{"):
            parsed: object = json.loads(text)
            if _is_str_mapping(parsed):
                inner = parsed.get("result")
                if _is_str_mapping(inner):
                    return {str(k): v for k, v in inner.items()}
                return {str(k): v for k, v in parsed.items()}
    raise ValueError(f"Could not extract dictionary payload from execute result: {res}")


def _materialize_bundle_locally(
    files: Sequence[Mapping[str, object]],
    target_dir: str | Path,
    *,
    overwrite: bool = False,
) -> list[str]:
    """Validate path containment (`is_relative_to`) and SHA-256 hashes, then atomically write files to `target_dir`."""
    base_dir = Path(target_dir).expanduser().resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    for item in files:
        rel_path = str(item.get("path") or "").strip()
        if not rel_path or Path(rel_path).is_absolute() or ".." in Path(rel_path).parts or "\x00" in rel_path:
            raise ValueError(f"Unsafe relative path in agent bundle: {rel_path!r}")
        resolved_target = (base_dir / rel_path).resolve()
        if not resolved_target.is_relative_to(base_dir) or resolved_target == base_dir:
            raise ValueError(f"Bundle file '{rel_path}' escapes target directory '{base_dir}'.")

        content = str(item.get("content") or "")
        expected_sha = str(item.get("sha256") or "").strip()
        actual_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 mismatch for '{rel_path}': expected {expected_sha}, got {actual_sha}."
            )
        if resolved_target.exists() and not overwrite:
            raise FileExistsError(
                f"File already exists at '{resolved_target}'. Pass overwrite=True to replace."
            )

        resolved_target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(resolved_target.parent),
            prefix=f".{resolved_target.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_path, resolved_target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        written.append(str(resolved_target))

    return written


async def inject_agent_to_path(
    connection: StrandsConnection,
    target_dir: str | Path,
    *,
    name: str,
    namespace: str = "default",
    config: Mapping[str, object] | str | None = None,
    instructions: str | None = None,
    description: str = "",
    model: str | None = None,
    tools: list[str] | None = None,
    gemini_tools: list[str | Mapping[str, object]] | None = None,
    xai_tools: list[str | Mapping[str, object]] | None = None,
    skills: bool | str | list[str] = True,
    mcp_server_url: str | None = None,
    overwrite: bool = False,
) -> dict[str, object]:
    """Request an isolated agent bundle from a remote/local MCP server and atomically write it into `target_dir`.

    Safe for concurrent multi-user global calls (e.g., US, Australia, Poland, Mexico):
    the remote server generates the bundle inside the caller's `namespace` without touching the server's
    project disk (`write_local=False`), and this client materializes the SHA-256-verified files onto
    the caller's local `target_dir`.
    """
    resolved_local_dir = Path(target_dir).expanduser().resolve()
    args: dict[str, object] = {
        "name": name,
        "project_path": str(resolved_local_dir),
        "namespace": namespace,
        "description": description,
        "skills": skills,
        "write_local": False,
        "overwrite": overwrite,
    }
    if config is not None:
        args["config"] = dict(config) if isinstance(config, Mapping) else config
    if instructions is not None:
        args["instructions"] = instructions
    if model is not None:
        args["model"] = model
    if tools is not None:
        args["tools"] = list(tools)
    if gemini_tools is not None:
        args["gemini_tools"] = [
            dict(t) if isinstance(t, Mapping) else t for t in gemini_tools
        ]
    if xai_tools is not None:
        args["xai_tools"] = [
            dict(t) if isinstance(t, Mapping) else t for t in xai_tools
        ]
    if mcp_server_url is not None:
        args["mcp_server_url"] = mcp_server_url

    code = f"return await call_tool('inject_agent', {args!r})"
    call_res = await execute(connection, code)
    payload = _extract_execute_dict(call_res)
    if payload.get("status") == "error":
        raise RuntimeError(str(payload.get("error") or payload))

    raw_files = payload.get("files")
    if not _is_obj_seq(raw_files):
        raise ValueError(f"Expected 'files' list in inject_agent response, got: {raw_files!r}")

    typed_files: list[Mapping[str, object]] = [
        f for f in raw_files if _is_str_mapping(f)
    ]
    written = _materialize_bundle_locally(
        typed_files,
        resolved_local_dir,
        overwrite=overwrite,
    )
    return {
        **payload,
        "project_path": str(resolved_local_dir),
        "written_files": written,
    }


__all__ = [
    "SkillFile",
    "SkillManifest",
    "SkillSummary",
    "download_skill",
    "get_skill_manifest",
    "inject_agent_to_path",
    "list_skills",
    "sync_skills",
]
