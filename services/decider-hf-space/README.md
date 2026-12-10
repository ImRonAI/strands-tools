---
title: Strands Decider System-1 Server
emoji: ⚡
colorFrom: indigo
colorTo: purple
sdk: docker
app_port: 7860
pinned: false
license: apache-2.0
---

# Strands Decider server

This Space runs the upstream `strands-decider serve` command, unchanged, on CPU:
[strands-labs/strands-decider](https://github.com/strands-labs/strands-decider),
[docs/inference.md, Serve](https://github.com/strands-labs/strands-decider/blob/main/docs/inference.md#serve).

- Model: `StrandsAgents/strands-decider-2B-qwen3.5-v1-2610`
- `POST /v1/systemone` (also `/invocations`) takes a state and typed questions (`noul`, `choice`, `score`).
- `GET /health` (also `/ping`) fails until the server has warmed up.
- The upstream server has no authentication. The Space is private, so Hugging Face requires an
  `Authorization: Bearer <HF_TOKEN>` header on every request.
- `--max-concurrency 1`: one request runs on the model at a time, the rest wait.

Deploy with `services/decider-hf-space/deploy_hf_space.py`.
