import { MockLanguageModelV4 } from "ai/test";

const usage = {
  inputTokens: { total: 1, noCache: 1, cacheRead: 0, cacheWrite: 0 },
  outputTokens: { total: 1, text: 1, reasoning: 0 },
};

type FixtureContentPart =
  | {
      readonly type: "tool-call";
      readonly toolCallId: string;
      readonly toolName: string;
      readonly input: string;
    }
  | { readonly type: "text-start"; readonly id: string }
  | { readonly type: "text-delta"; readonly id: string; readonly delta: string }
  | { readonly type: "text-end"; readonly id: string };

type FixtureStreamPart =
  | FixtureContentPart
  | { readonly type: "stream-start"; readonly warnings: [] }
  | {
      readonly type: "finish";
      readonly finishReason: {
        readonly unified: "stop" | "tool-calls";
        readonly raw: "stop" | "tool-calls";
      };
      readonly usage: typeof usage;
    };

function fixtureStream(
  content: FixtureContentPart[],
  reason: "stop" | "tool-calls",
) {
  return {
    stream: new ReadableStream<FixtureStreamPart>({
      start(controller) {
        controller.enqueue({ type: "stream-start", warnings: [] });
        for (const part of content) controller.enqueue(part);
        controller.enqueue({
          type: "finish",
          finishReason: { unified: reason, raw: reason },
          usage,
        });
        controller.close();
      },
    }),
  };
}

const PREFAB_CODE = `from prefab_ui.app import PrefabApp
from prefab_ui.components import Column, Heading, Text
with PrefabApp() as app:
    with Column():
        Heading("Route contract")
        Text("The fixture rendered successfully.")`;

// The main agent's tools are `prompt_MoO` and the generative UI tools, so the scripted
// call is `generate_prefab_ui`.
export function createPrefabModel(): MockLanguageModelV4 {
  return new MockLanguageModelV4({
    doStream: [
      fixtureStream(
        [
          {
            type: "tool-call",
            toolCallId: "generate-prefab",
            toolName: "generate_prefab_ui",
            input: JSON.stringify({ code: PREFAB_CODE }),
          },
        ],
        "tool-calls",
      ),
      fixtureStream(
        [
          { type: "text-start", id: "final" },
          { type: "text-delta", id: "final", delta: "Done." },
          { type: "text-end", id: "final" },
        ],
        "stop",
      ),
    ],
  });
}

export function createTextModel(): MockLanguageModelV4 {
  return new MockLanguageModelV4({
    doStream: fixtureStream(
      [
        { type: "text-start", id: "final" },
        { type: "text-delta", id: "final", delta: "Done." },
        { type: "text-end", id: "final" },
      ],
      "stop",
    ),
  });
}

export function createFailingModel(): MockLanguageModelV4 {
  return new MockLanguageModelV4({
    doStream: async () => {
      throw new Error("fixture stream failure");
    },
  });
}
