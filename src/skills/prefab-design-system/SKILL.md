---
name: prefab-design-system
description: Host-adaptive design system and component routing guide for Strands FastMCP Prefab UI and Custom HTML MCP Apps. Use whenever building or styling UIs with show_places, show_places_map, show_weather, show_comparison, show_comparison_profiles, or generate_prefab_ui.
---

# Strands Host-Adaptive Prefab Design System

Never emit unstyled or default-looking components. Every UI rendered by the server must follow the **Host-Adaptive House Design System** (`skill://prefab-design-system/assets/house.css`), which bridges the 77 MCP Apps host style variables (`--color-*`, `--font-*`, `--border-radius-*`, `--shadow-*`) and `hostContext.theme` onto Prefab's shadcn tokens and styles every built-in `.pf-*` and signature `.sx-*` class.

## 1. Curated Interactive UI Tools First (Do Not Free-Write These in `generate_prefab_ui`)

Always prefer the root curated UI tools over `generate_prefab_ui` whenever the user is browsing, shortlisting, or comparing structured options — leverage these heavily to make the host application deeply interactive:

1. **Interactive Option Cards & Shortlist Grid (`show_places`)**:
   - Use whenever presenting **any set of comparable options, entities, or directory results** — for example, **products, contacts, SaaS tools, vendors, software plans, hotels, restaurants, businesses, healthcare providers, or facilities**.
   - Renders a responsive grid of host-adaptive cards with photo or monogram media tiles, status badge, rating/price/fit metadata, highlight tags, bookmark **Shortlist** toggle, contextual action footer (e.g., `Website`, `Call`, `Directions`, primary `Ask agent` / `Book` CTA), expandable `Details`, and a sticky Shortlist tray with **`Compare (n)`** that launches the interactive 3-level comparison flow.
2. **Interactive Map with Pinned Locations & Action Hover Cards (`show_places_map`)**:
   - Custom HTML MCP App (`MapLibre GL JS 5.24.0` + `OpenFreeMap` light/dark vector tiles) with numbered pins, rich hover/tap cards with working host actions (`openLink`, `sendMessage`, clipboard copy, shortlist toggle), and a synced side list.
   - **Coordinates requirement**: Each pinned item requires `latitude` and `longitude`. If you only have a ZIP code or street address, web-search the ZIP code or address for coordinates before calling `show_places_map`.
   - **Licensing requirement**: Never pass Google Places data into `show_places_map` (Google Maps Platform terms prohibit displaying Google Places content on non-Google maps).
3. **Weather & Forecast (`show_weather`)**:
   - Server-side Google Weather API + Geocoding component (defaults to `units="imperial"` for Fahrenheit and mph). Accepts either `location` (city, address, or ZIP) or `latitude`/`longitude`.
4. **3-Level Interactive Comparison Flow (`show_comparison` & `show_comparison_profiles`)**:
   - Works for **any comparable options** (products, contacts, vendors, plans, providers, locations, tools):
   - **Level 1 (`show_comparison`)**: Side-by-side comparison matrix with best values highlighted (`.sx-best`), inline `[n]` source citations, selectable `SuggestedField` chips (`Add & refresh` to research more dimensions on demand), and a `Go deeper` button.
   - **Level 2 (`show_comparison_profiles`)**: Side-by-side rich profiles per option with a fit-score `Ring` (0–100), rationale, summary, strengths, watch-outs, key facts, and expandable accordion sections.
   - **Level 3 (`Dig deeper`)**: Re-calls `show_comparison_profiles` with newly researched sections added to the target profile(s).

## 2. Styling Free-Form `generate_prefab_ui` Output

When you need a custom UI that is not covered by the five curated tools above:

1. Read `skill://prefab-design-system/assets/house.css` (via `read_resource` inside `execute`) and pass it in `data={"house_css": house_css}` to `generate_prefab_ui`.
2. Return a `PrefabApp(css=[data["house_css"]], view=view, state=...)` so the host token bridge and `.pf-*` / `.sx-*` styles are active.
3. Follow the copy-ready component patterns in `skill://prefab-design-system/references/recipes.md`.
4. Respect Generative UI's fixed Pyodide CSP: do not embed external map tiles, external web fonts, or arbitrary third-party image URLs inside `generate_prefab_ui`.
