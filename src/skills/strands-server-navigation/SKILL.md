---
name: strands-server-navigation
description: Operating manual for navigating the Strands Tools FastMCP server, its non-blocking Mixture of Orchestrators (prompt_MoO), Prefab MCP Apps UI, domain CodeMode meta-tools, skills.sh dynamic skill lifecycle, and MCP/A2A clients.
---

# Strands Server, MCP App & Client Navigation

## 1. Host Agent Surface (Root MCP Server — 12 Tools on Wire)

The root server stays intentionally lean: **8 model-visible tools** plus **4 app-only callbacks** (`visibility: ["app"]`). Never expect low-level domain tools on the root server — all 14 operational domains live behind `prompt_MoO`.

- **Start work (non-blocking):** `prompt_MoO(prompt="...")` returns immediately with `run_id` and `status: "planning"`. In the background, `StrandsDeciderRouter` and the Prompt Agent stream a concurrent/sequential DAG plan (`depends_on`) via native Strands `Agent.stream_async`.
- **Stream progress & read outputs:** `prompt_MoO(run_id="...")` returns live planning/execution frames (`decider`, `prompt_agent`, and each domain orchestrator's active tools, reasoning progress, and streamed output) and completed results.
- **Revise or follow up (non-blocking):** `prompt_MoO(run_id="...", feedback="...")` returns immediately with `status: "planning"` to stream a revised or follow-up plan.
- **Plan & Confirmation MCP App (`FastMCPApp` + `PrefabApp`):** renders inline with native Prefab `SetInterval` polling `moo_poll_run` every 1.5 s. Only the user (via the view) clicks `Approve` (`moo_approve_plan`), `Revise plan` (`moo_revise_plan`), or `Reject` (`moo_reject_plan`).
- **Interactive Generative UI:** as results arrive, present structured options with `show_places` (for any comparable options: products, contacts, vendors, plans, businesses, providers, facilities), `show_comparison` → `show_comparison_profiles` (3-level comparison + `Add & refresh` + `Dig deeper`), `show_places_map` (vector map with lat/lng pins), `show_weather`, or `generate_prefab_ui` + `search_prefab_components` styled with `skill://prefab-design-system/assets/house.css`.

## 2. Domain Orchestrator Surface (CodeMode Meta-Tools)

Each of the 14 domains (`gov`, `devops`, `sec`, `device`, `research`, `bio`, `care`, `work`, `art`, `fin`, `omni`, `data`, `store`, `mem`) runs as its own FastMCP CodeMode server exposing 4 meta-tools:

1. `<domain>_get_tags()` — inspect tool categories in this domain.
2. `<domain>_search(query="...", tags=[...])` — find matching tools, proxied MCP tools, and OpenAPI tools.
3. `<domain>_get_schema(tools=[...], detail="detailed")` — ALWAYS read full parameter schemas before calling unfamiliar tools.
4. `<domain>_execute(code="...")` — run async Python inside the Monty sandbox using ONLY `await call_tool(tool_name, params_dict)` (no OS/shell/stdlib imports inside Monty).

All subagents (`subagent`, `use_skill`, `use_agent`, `graph`, `swarm`, `workflow`) inherit the same 4 domain CodeMode meta-tools and parent model automatically.

## 3. Dynamic `skills.sh` Lifecycle (Baseline Tools in Every Domain)

Instead of bundling hundreds of static skills, every domain orchestrator has 5 baseline skill tools inside CodeMode:

- **`skills_find(query, view, curated, owner, source, page, per_page)`** — searches the `skills.sh` catalog (`GET https://skills.sh/api/v1/skills/search`, `/skills`, `/skills/curated` when `VERCEL_OIDC_TOKEN` is configured, or `npx --yes skills find` locally).
- **`skills_audit(skill_id)`** — queries `GET https://skills.sh/api/v1/skills/audit/{source}/{skill}` (Gen Agent Trust Hub, Socket, Snyk, Runlayer, ZeroLeaks) before installing third-party skills.
- **`skills_add(source, skill, rename)`** — installs a skill from `skills.sh` (via `/api/v1/skills/{id}` file tree when authenticated or `npx --yes skills add ... -y --copy`) directly into the server's writable skills directory (`STRANDS_SKILLS_DIR` or `src/skills`) and refreshes the live skill registry immediately.
- **`skills_create(name, description, body, files)`** — authors a new Agent Skill (`SKILL.md` with valid frontmatter + optional `references/`, `scripts/`, `assets/`) following `skill-creator`.
- **`skills_edit(name, content, file_path, target, replacement)`** — updates an existing skill's `SKILL.md` or supporting file and refreshes the registry.

Read installed skills anytime via `list_available_skills`, `skill`, `use_skill`, or `list_resources` / `read_resource` (`skill://{name}/SKILL.md`, `skill://{name}/_manifest`, `skill://{name}/{path*}`).

## 4. Client, Transport & Multi-Agent Formations

- **Streamable HTTP Transport:** served at `/mcp` via FastMCP's `http_app(event_store=EventStore(), retry_interval=2000)` with resumable SSE (`Last-Event-ID`).
- **Formations & Fixtures:** compose mixed concurrent (`depends_on: []`) and sequential (`depends_on: ["upstream"]`) workflows via native Strands `GraphBuilder` (`graph` / `swarm` / `workflow`), and promote verified formations into persistent domain tools via `inject_as_fixture`.
- **External MCP & A2A:** connect external MCP servers with `mcp_client` (or proxied mounts like `rea`, `cms_coverage_mcp_server`, `healthcare_mcp_public`) and inter-orchestrator calls via native Strands `A2AServer` / `A2AAgent`.
