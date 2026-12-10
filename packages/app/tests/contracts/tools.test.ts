import { expect, inject, test } from "vitest";

import { createOubliaiMcpClient } from "../../src/mcp/client.js";
import { callExecute, modelVisibleToolSet } from "../../src/mcp/tools.js";

// What the server offers the main agent: `prompt_MoO` and the generative UI tools.
// The meta tools are app-only.
const MAIN_AGENT_TOOLS = [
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
];

test("model tool set is prompt_MoO and the generative UI tools", async () => {
  const url = process.env["OUBLIAI_TEST_MCP_URL"] ?? inject("mcpUrl");
  const token = process.env["OUBLIAI_TEST_TOKEN"] ?? inject("e2eToken");
  const client = await createOubliaiMcpClient({ url, token });

  try {
    const tools = await modelVisibleToolSet(client);

    expect(Object.keys(tools).sort()).toEqual(MAIN_AGENT_TOOLS);
  } finally {
    await client.close();
  }
});

test("execute preserves the raw Prefab structured content", async () => {
  const url = process.env["OUBLIAI_TEST_MCP_URL"] ?? inject("mcpUrl");
  const token = process.env["OUBLIAI_TEST_TOKEN"] ?? inject("e2eToken");
  const client = await createOubliaiMcpClient({ url, token });

  try {
    const result = await callExecute(
      client,
      "return await call_tool('google_workspace', {})",
    );

    expect(result.structuredContent).toMatchObject({
      $prefab: { version: "0.3" },
    });
  } finally {
    await client.close();
  }
});

test("connection rejects an invalid bearer token", async () => {
  const url = process.env["OUBLIAI_TEST_MCP_URL"] ?? inject("mcpUrl");

  await expect(
    createOubliaiMcpClient({ url, token: "invalid-token" }),
  ).rejects.toThrow();
});
