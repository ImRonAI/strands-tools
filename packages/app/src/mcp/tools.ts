import { splitMCPAppTools } from "@ai-sdk/mcp";
import type {
  CallToolResult,
  ListToolsResult,
  MCPClient,
} from "@ai-sdk/mcp";

// The server marks each tool's audience (`_meta.ui.visibility`). `splitMCPAppTools`
// is the adapter's own reading of that mark, so the model gets exactly the tools
// the server offers it.
export function listModelVisibleToolNames(
  definitions: ListToolsResult,
): string[] {
  return splitMCPAppTools(definitions)
    .modelVisible.tools.map(({ name }) => name)
    .sort();
}

export async function modelVisibleToolSet(client: MCPClient) {
  const definitions = await client.listTools();
  return client.toolsFromDefinitions(splitMCPAppTools(definitions).modelVisible);
}

export function callExecute(
  client: MCPClient,
  code: string,
): Promise<CallToolResult> {
  return client.callTool({
    name: "execute",
    arguments: { code },
  });
}
