# pyright: strict
"""Native `skills.sh` discovery, security audit, install, create, and edit tools for domain orchestrators.

Uses the official `https://skills.sh/api/v1/*` HTTPS API when `VERCEL_OIDC_TOKEN` is present
(read fresh per request, never cached at module scope) and the official `npx --yes skills` CLI
when running locally without a Vercel OIDC token. `GET /api/v1/skills/audit/{source}/{skill}`
works directly over HTTPS with or without `VERCEL_OIDC_TOKEN`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Final, Literal, cast

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.base import Tool
from mcp_types import ToolAnnotations
from pydantic import Field

from strands_server.catalog_loader import SKILLS_DIR

SKILLS_SH_BASE_URL: Final[str] = "https://skills.sh"
_VALID_SKILL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ANSI_ESCAPE_RE: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_CLI_RESULT_RE: Final[re.Pattern[str]] = re.compile(r"^([^\s@]+@[^\s]+)\s+([\d.,KkMm]+)\s+installs$")

BASELINE_SKILLS_SH_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "skills_find",
        "skills_audit",
        "skills_add",
        "skills_create",
        "skills_edit",
    }
)


def resolve_writable_skills_dir() -> Path:
    """Return the writable skills directory (`STRANDS_SKILLS_DIR` override or repo `src/skills`)."""
    override = os.environ.get("STRANDS_SKILLS_DIR", "").strip()
    target = Path(override).expanduser().resolve() if override else SKILLS_DIR.resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def _vercel_oidc_headers() -> dict[str, str]:
    """Read `VERCEL_OIDC_TOKEN` fresh per request (tokens rotate every ~12 h)."""
    token = os.environ.get("VERCEL_OIDC_TOKEN", "").strip()
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def _validate_skill_name(name: str) -> str:
    cleaned = name.strip()
    if not _VALID_SKILL_NAME_RE.match(cleaned):
        raise ToolError(
            f"Invalid skill name {name!r}: must be 1–64 lowercase alphanumeric characters or hyphens, "
            "starting with a letter or digit."
        )
    return cleaned


def _safe_child_path(root: Path, rel_path: str) -> Path:
    rel = Path(rel_path.strip().lstrip("/"))
    if not str(rel) or rel.is_absolute() or ".." in rel.parts:
        raise ToolError(f"Unsafe relative path {rel_path!r} outside skill directory.")
    resolved_root = root.resolve()
    resolved = (resolved_root / rel).resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ToolError(f"Path {rel_path!r} escapes skill directory.")
    return resolved


def _refresh_skill_registries() -> None:
    """Invalidate in-process skill caches so newly installed, created, or edited skills take effect immediately."""
    try:
        from strands_graph_tool.graph import registered_skills

        registered_skills.cache_clear()
    except Exception:
        pass
    try:
        from strands_server.operations import clear_discovered_skills_cache

        clear_discovered_skills_cache()
    except Exception:
        pass
    try:
        from strands_server.skills_provider import clear_skills_provider_cache

        clear_skills_provider_cache()
    except Exception:
        pass


async def _run_npx_skills(*args: str, cwd: Path | None = None, timeout_seconds: float = 90.0) -> tuple[int, str, str]:
    """Invoke the official `npx --yes skills ...` CLI without blocking the event loop."""
    proc = await asyncio.create_subprocess_exec(
        "npx",
        "--yes",
        "skills",
        *args,
        cwd=str(cwd) if cwd is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        proc.kill()
        await proc.communicate()
        raise TimeoutError(f"`npx skills {' '.join(args)}` timed out after {timeout_seconds:.0f}s.")
    stdout = _ANSI_ESCAPE_RE.sub("", raw_out.decode("utf-8", errors="replace"))
    stderr = _ANSI_ESCAPE_RE.sub("", raw_err.decode("utf-8", errors="replace"))
    return proc.returncode or 0, stdout, stderr


def _parse_cli_find_output(stdout: str, limit: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for idx, line in enumerate(lines):
        match = _CLI_RESULT_RE.match(line)
        if not match:
            continue
        pkg_skill, installs_str = match.group(1), match.group(2)
        source, _, slug = pkg_skill.partition("@")
        url = ""
        if idx + 1 < len(lines) and "https://skills.sh/" in lines[idx + 1]:
            url = lines[idx + 1].split("https://", 1)[1]
            url = f"https://{url.strip()}"
        results.append(
            {
                "id": f"{source}/{slug}",
                "slug": slug,
                "name": slug,
                "source": source,
                "installs": installs_str,
                "url": url or f"{SKILLS_SH_BASE_URL}/{source}/{slug}",
                "install_arg": pkg_skill,
            }
        )
        if len(results) >= limit:
            break
    return results


async def skills_find(
    query: Annotated[
        str,
        Field(description="Search keywords (e.g. 'fastmcp', 'react native', 'openfda'). Leave empty for leaderboard."),
    ] = "",
    view: Annotated[
        Literal["all-time", "trending", "hot"],
        Field(description="Leaderboard view when `query` is empty (`VERCEL_OIDC_TOKEN` required for leaderboard)."),
    ] = "all-time",
    curated: Annotated[
        bool,
        Field(description="If true, fetch the official first-party curated catalog (`/api/v1/skills/curated`)."),
    ] = False,
    owner: Annotated[
        str | None,
        Field(description="Optional GitHub owner filter (e.g. 'vercel-labs', 'prefecthq', 'anthropics')."),
    ] = None,
    source: Annotated[
        str | None,
        Field(description="Exact GitHub repo `owner/repo` for all-time repository sync listing."),
    ] = None,
    page: Annotated[int, Field(ge=0, description="0-indexed page number for leaderboard pagination.")] = 0,
    per_page: Annotated[int, Field(ge=1, le=200, description="Maximum results to return (1–200).")] = 20,
) -> dict[str, Any]:
    """Search or browse the `skills.sh` Agent Skills registry.

    Uses `https://skills.sh/api/v1/*` when `VERCEL_OIDC_TOKEN` is set, and falls back to the official
    `npx --yes skills find` CLI when running locally without a Vercel OIDC token.
    """
    headers = _vercel_oidc_headers()
    cleaned_query = query.strip()

    if headers:
        async with httpx.AsyncClient(base_url=SKILLS_SH_BASE_URL, headers=headers, timeout=30.0) as client:
            if curated:
                resp = await client.get("/api/v1/skills/curated")
            elif cleaned_query:
                params: dict[str, Any] = {"q": cleaned_query, "limit": per_page}
                if owner:
                    params["owner"] = owner.strip()
                resp = await client.get("/api/v1/skills/search", params=params)
            else:
                params = {"view": view, "page": page, "per_page": per_page}
                if source:
                    params["source"] = source.strip()
                resp = await client.get("/api/v1/skills", params=params)
        if resp.is_success:
            payload: object = resp.json()
            if isinstance(payload, dict):
                return {"transport": "skills.sh/api/v1", **cast(dict[str, Any], payload)}
            return {"transport": "skills.sh/api/v1", "data": payload}
        return {
            "transport": "skills.sh/api/v1",
            "status_code": resp.status_code,
            "error": resp.text,
        }

    # Unauthenticated local fallback via official `npx --yes skills find` CLI
    if not cleaned_query:
        return {
            "transport": "npx_skills_cli",
            "error": (
                "Pass a `query` (minimum 2 characters) to search via `npx skills find`, "
                "or set `VERCEL_OIDC_TOKEN` to query the `/api/v1/skills` leaderboard and `/api/v1/skills/curated`."
            ),
            "data": [],
        }
    cli_args: list[str] = ["find", cleaned_query]
    if owner:
        cli_args.extend(["--owner", owner.strip()])
    code, stdout, stderr = await _run_npx_skills(*cli_args)
    if code != 0:
        return {"transport": "npx_skills_cli", "exit_code": code, "error": stderr or stdout, "data": []}
    rows = _parse_cli_find_output(stdout, limit=per_page)
    return {
        "transport": "npx_skills_cli",
        "query": cleaned_query,
        "count": len(rows),
        "data": rows,
    }


async def skills_audit(
    skill_id: Annotated[
        str,
        Field(
            description=(
                "Stable skills.sh skill id in `{source}/{slug}` form, e.g. "
                "'vercel-labs/skills/find-skills', 'prefecthq/fastmcp/fastmcp-server', or 'mintlify.com/mintlify'."
            )
        ),
    ],
) -> dict[str, Any]:
    """Fetch security audit verdicts for a `skills.sh` skill from Gen Agent Trust Hub, Socket, Snyk, Runlayer, and ZeroLeaks."""
    cleaned = skill_id.strip().strip("/")
    if not cleaned or "/" not in cleaned:
        raise ToolError("`skill_id` must have the form '{source}/{slug}', e.g. 'vercel-labs/skills/find-skills'.")
    headers = _vercel_oidc_headers()
    async with httpx.AsyncClient(base_url=SKILLS_SH_BASE_URL, headers=headers, timeout=30.0) as client:
        resp = await client.get(f"/api/v1/skills/audit/{cleaned}")
    if resp.status_code == 404:
        return {
            "id": cleaned,
            "audits": [],
            "note": "No partner security audit exists for this skill yet (404).",
        }
    if not resp.is_success:
        raise ToolError(f"skills.sh audit request failed with HTTP {resp.status_code}.")
    payload: object = resp.json()
    return cast(dict[str, Any], payload) if isinstance(payload, dict) else {"id": cleaned, "raw": payload}


async def skills_add(
    source: Annotated[
        str,
        Field(
            description=(
                "Skill source: `owner/repo` (with `skill`), `owner/repo@skill`, full GitHub/well-known URL, "
                "or full skills.sh id `{source}/{slug}`."
            )
        ),
    ],
    skill: Annotated[
        str | None,
        Field(description="Specific skill slug to install when `source` is a multi-skill repo (e.g. 'fastmcp-server')."),
    ] = None,
    rename: Annotated[
        str | None,
        Field(description="Optional local folder name override for the installed skill."),
    ] = None,
    bypass_audit: Annotated[
        bool,
        Field(description="Skip skills.sh CLI audit confirmation prompt when installing via CLI."),
    ] = False,
) -> dict[str, Any]:
    """Install a skill from `skills.sh` into this server's writable skills directory and refresh the live skill registry.

    Uses `GET https://skills.sh/api/v1/skills/{source}/{skill}` directly when `VERCEL_OIDC_TOKEN` is configured,
    or runs the official `npx --yes skills add ... -y --copy` CLI otherwise.
    """
    skills_root = resolve_writable_skills_dir()
    cleaned_source = source.strip()
    cleaned_skill = skill.strip() if skill else None
    if "@" in cleaned_source and cleaned_skill is None and not cleaned_source.startswith("http"):
        cleaned_source, _, cleaned_skill = cleaned_source.partition("@")

    # Fast native API path when VERCEL_OIDC_TOKEN is present and we have `{source}/{slug}`
    headers = _vercel_oidc_headers()
    if headers:
        skill_id: str | None = None
        if cleaned_skill and not cleaned_source.startswith("http"):
            skill_id = f"{cleaned_source.strip('/')}/{cleaned_skill.strip('/')}"
        elif cleaned_source.count("/") >= 2 and not cleaned_source.startswith("http"):
            skill_id = cleaned_source.strip("/")
        if skill_id is not None:
            async with httpx.AsyncClient(base_url=SKILLS_SH_BASE_URL, headers=headers, timeout=30.0) as client:
                resp = await client.get(f"/api/v1/skills/{skill_id}")
            if resp.is_success:
                data = cast(dict[str, Any], resp.json())
                raw_files: object = data.get("files")
                if isinstance(raw_files, list) and raw_files:
                    slug_raw = rename or str(data.get("slug") or skill_id.rsplit("/", 1)[-1])
                    target_name = _validate_skill_name(slug_raw.lower().replace("_", "-"))
                    dest_dir = skills_root / target_name
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    written_files: list[str] = []
                    for entry in cast(list[object], raw_files):
                        if not isinstance(entry, Mapping):
                            continue
                        emap = cast(Mapping[str, Any], entry)
                        rel_path = str(emap.get("path", "")).strip()
                        contents = str(emap.get("contents", ""))
                        if not rel_path:
                            continue
                        out_path = _safe_child_path(dest_dir, rel_path)
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_text(contents, encoding="utf-8")
                        written_files.append(rel_path)
                    _refresh_skill_registries()
                    return {
                        "status": "installed",
                        "transport": "skills.sh/api/v1",
                        "id": data.get("id", skill_id),
                        "name": target_name,
                        "hash": data.get("hash"),
                        "skill_dir": str(dest_dir),
                        "files": sorted(written_files),
                        "skill_md_uri": f"skill://{target_name}/SKILL.md",
                    }

    # Official `npx --yes skills add` CLI path (stages in temp project dir then copies into skills_root)
    with tempfile.TemporaryDirectory(prefix="strands-skills-add-") as tmp:
        tmp_path = Path(tmp)
        cli_args: list[str] = ["add", cleaned_source, "-a", "claude-code", "-y", "--copy", "--json"]
        if cleaned_skill:
            cli_args.extend(["-s", cleaned_skill])
        if rename:
            cli_args.extend(["--rename", _validate_skill_name(rename)])
        if bypass_audit:
            cli_args.append("--bypass-audit")

        code, stdout, stderr = await _run_npx_skills(*cli_args, cwd=tmp_path)
        if code != 0:
            raise ToolError(f"`npx skills add` failed (exit {code}): {(stderr or stdout).strip()[:500]}")

        installed: list[dict[str, Any]] = []
        seen_skill_dirs: set[Path] = set()
        for skill_md in sorted(tmp_path.rglob("SKILL.md")):
            src_dir = skill_md.parent.resolve()
            if src_dir in seen_skill_dirs:
                continue
            seen_skill_dirs.add(src_dir)
            raw_name = rename or src_dir.name
            target_name = _validate_skill_name(raw_name.lower().replace("_", "-"))
            dest_dir = skills_root / target_name
            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            shutil.copytree(src_dir, dest_dir)
            files = sorted(str(p.relative_to(dest_dir)) for p in dest_dir.rglob("*") if p.is_file())
            installed.append(
                {
                    "name": target_name,
                    "skill_dir": str(dest_dir),
                    "files": files,
                    "skill_md_uri": f"skill://{target_name}/SKILL.md",
                }
            )

        if not installed:
            parsed_cli: object = None
            try:
                parsed_cli = json.loads(stdout)
            except Exception:
                parsed_cli = stdout.strip()
            raise ToolError(f"`npx skills add` produced no SKILL.md files. Output: {str(parsed_cli)[:500]}")

    _refresh_skill_registries()
    return {
        "status": "installed",
        "transport": "npx_skills_cli",
        "installed": installed,
    }


def skills_create(
    name: Annotated[
        str,
        Field(description="Skill slug (1–64 lowercase alphanumeric characters or hyphens, e.g. 'cms-lcd-audit')."),
    ],
    description: Annotated[
        str,
        Field(description="Concise trigger description stating what the skill does and when agents should use it."),
    ],
    body: Annotated[
        str,
        Field(description="Markdown body of `SKILL.md` (instructions, steps, examples; frontmatter is generated automatically)."),
    ],
    files: Annotated[
        dict[str, str] | None,
        Field(
            description=(
                "Optional supporting files map `{relative_path: content}`, e.g. "
                "`{'references/guide.md': '...', 'scripts/check.py': '...'}`."
            )
        ),
    ] = None,
    overwrite: Annotated[bool, Field(description="Allow overwriting an existing skill directory with the same name.")] = False,
) -> dict[str, Any]:
    """Create a new valid Agent Skill (`SKILL.md` + optional supporting files) and refresh the live skill registry."""
    skill_name = _validate_skill_name(name)
    desc_clean = " ".join(description.strip().splitlines())
    if not desc_clean:
        raise ToolError("`description` must be non-empty.")

    skills_root = resolve_writable_skills_dir()
    dest_dir = skills_root / skill_name
    if dest_dir.exists() and not overwrite:
        raise ToolError(
            f"Skill {skill_name!r} already exists. Use `skills_edit` or pass `overwrite=True`."
        )
    dest_dir.mkdir(parents=True, exist_ok=True)

    escaped_desc = json.dumps(desc_clean)
    skill_md_text = f"---\nname: {skill_name}\ndescription: {escaped_desc}\n---\n\n{body.lstrip()}"
    if not skill_md_text.endswith("\n"):
        skill_md_text += "\n"
    (dest_dir / "SKILL.md").write_text(skill_md_text, encoding="utf-8")

    written: list[str] = ["SKILL.md"]
    if files:
        for rel_path, content in files.items():
            out_path = _safe_child_path(dest_dir, rel_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(content, encoding="utf-8")
            written.append(str(out_path.relative_to(dest_dir)))

    _refresh_skill_registries()
    return {
        "status": "created",
        "name": skill_name,
        "skill_dir": str(dest_dir),
        "files": sorted(written),
        "skill_md_uri": f"skill://{skill_name}/SKILL.md",
    }


def skills_edit(
    name: Annotated[str, Field(description="Name of the existing skill directory to edit.")],
    file_path: Annotated[
        str,
        Field(description="Relative path inside the skill folder to edit (defaults to 'SKILL.md')."),
    ] = "SKILL.md",
    content: Annotated[
        str | None,
        Field(description="Full replacement file content. Mutually exclusive with `target`/`replacement`."),
    ] = None,
    target: Annotated[
        str | None,
        Field(description="Exact existing substring to replace when making a targeted edit."),
    ] = None,
    replacement: Annotated[
        str | None,
        Field(description="Replacement text for `target`."),
    ] = None,
) -> dict[str, Any]:
    """Edit an existing skill's `SKILL.md` or supporting file (`references/`, `scripts/`, `assets/`) and refresh the registry."""
    skill_name = _validate_skill_name(name)
    skills_root = resolve_writable_skills_dir()
    dest_dir = skills_root / skill_name
    if not dest_dir.is_dir():
        raise ToolError(f"Skill {skill_name!r} does not exist. Use `skills_create` first.")

    file_target = _safe_child_path(dest_dir, file_path)
    if content is not None:
        if target is not None or replacement is not None:
            raise ToolError("Provide either `content` (full write) OR `target` + `replacement`, not both.")
        file_target.parent.mkdir(parents=True, exist_ok=True)
        file_target.write_text(content, encoding="utf-8")
        mode = "replaced_file"
    elif target is not None and replacement is not None:
        if not file_target.exists():
            raise ToolError(f"File {file_path!r} does not exist in skill {skill_name!r}.")
        existing = file_target.read_text(encoding="utf-8")
        if target not in existing:
            raise ToolError(f"Target substring was not found in {skill_name}/{file_path}.")
        file_target.write_text(existing.replace(target, replacement, 1), encoding="utf-8")
        mode = "patched_substring"
    else:
        raise ToolError("Provide `content` (full write) or both `target` and `replacement`.")

    _refresh_skill_registries()
    return {
        "status": "updated",
        "mode": mode,
        "name": skill_name,
        "file_path": str(file_target.relative_to(dest_dir)),
        "skill_dir": str(dest_dir),
        "skill_md_uri": f"skill://{skill_name}/SKILL.md",
    }


def register_skills_sh_tools(server: FastMCP, *, domain_tag: str | None = None) -> None:
    """Register the 5 baseline `skills.sh` tools (`skills_find`, `skills_audit`, `skills_add`, `skills_create`, `skills_edit`)."""
    base_tags = {"skills", "skills_sh", "agent_skills"}
    if domain_tag:
        base_tags.add(domain_tag)

    server.add_tool(
        Tool.from_function(
            skills_find,
            name="skills_find",
            tags={*base_tags, "discovery"},
            annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
            meta={"domain_suite": "skills"},
        )
    )
    server.add_tool(
        Tool.from_function(
            skills_audit,
            name="skills_audit",
            tags={*base_tags, "security", "audit"},
            annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True),
            meta={"domain_suite": "skills"},
        )
    )
    server.add_tool(
        Tool.from_function(
            skills_add,
            name="skills_add",
            tags={*base_tags, "install"},
            meta={"domain_suite": "skills"},
        )
    )
    server.add_tool(
        Tool.from_function(
            skills_create,
            name="skills_create",
            tags={*base_tags, "author"},
            meta={"domain_suite": "skills"},
        )
    )
    server.add_tool(
        Tool.from_function(
            skills_edit,
            name="skills_edit",
            tags={*base_tags, "author"},
            meta={"domain_suite": "skills"},
        )
    )


__all__ = [
    "BASELINE_SKILLS_SH_TOOLS",
    "SKILLS_SH_BASE_URL",
    "register_skills_sh_tools",
    "resolve_writable_skills_dir",
    "skills_add",
    "skills_audit",
    "skills_create",
    "skills_edit",
    "skills_find",
]
