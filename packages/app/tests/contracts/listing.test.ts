// RED contract: model-visible default listing is exactly the four workspace tools.
//
// The mcp module under test does not exist yet; this failure is the contract the
// mcp worker implements against. The fixture server URL + token arrive through
// the vitest global setup (process.env plus ProvidedContext).

import { test, expect, inject } from "vitest";

import {
  createMCPClient,
  mcpAppClientCapabilities,
  splitMCPAppTools,
} from "@ai-sdk/mcp";

// eslint-disable-next-line @typescript-eslint/consistent-type-imports
import { listModelVisibleToolNames } from "../../src/mcp/tools.js";

test("default listing offers the model prompt_MoO and the generative UI tools", async () => {
  const url = process.env["OUBLIAI_TEST_MCP_URL"] ?? inject("mcpUrl");
  const token = process.env["OUBLIAI_TEST_TOKEN"] ?? inject("e2eToken");

  const client = await createMCPClient({
    transport: {
      type: "http",
      url,
      headers: { Authorization: `Bearer ${token}` },
    },
    capabilities: mcpAppClientCapabilities,
  });

  try {
    const listed = await client.listTools();
    // splitMCPAppTools is part of the adapter contract; the helper under test
    // must agree with its model-visible bucket. The meta tools are app-only.
    const split = splitMCPAppTools(listed);
    expect(split.modelVisible.tools.map(({ name }) => name).sort()).toEqual(
      listModelVisibleToolNames(listed),
    );
    expect(listModelVisibleToolNames(listed)).toEqual([
      "choose",
      "file_manager",
      "generate_prefab_ui",
      "list_files",
      "prompt_MoO",
      "read_file",
      "request_approval",
      "search_prefab_components",
      "show_comparison",
      "show_comparison_profiles",
      "show_places",
      "show_places_map",
      "show_weather",
    ]);
    const appVisible = split.appVisible.tools.map(({ name }) => name);
    for (const metaTool of ["execute", "get_schema", "get_tags", "search", "care_execute"]) {
      expect(appVisible).toContain(metaTool);
      expect(listModelVisibleToolNames(listed)).not.toContain(metaTool);
    }
  } finally {
    await client.close();
  }
});
