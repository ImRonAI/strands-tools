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

# Strands Decider System-1 HTTP Server

Production-ready System-1 Decider HTTP Gateway for Strands Mixture of Orchestrators (MoO).
Centralized HTTP microservice serving high-throughput parallel domain elicitation across 15 FastMCP namespaces (`meta`, `gov`, `devops`, `sec`, `device`, `research`, `bio`, `care`, `work`, `art`, `fin`, `omni`, `data`, `store`, `mem`) plus 3 execution control signals.

## Why Centralized HTTP Service?
Deploying the Decider as a centralized HTTP server ensures a single, uniform routing contract across the entire agent fleet—preventing client hardware fragmentation or local runtime inconsistencies across macOS, Linux, Windows, or Cloud VMs.

## Deployment Details
- **Hardware**: Hugging Face Spaces Free Tier (16 GB RAM / 2 vCPU `cpu-basic`) or any Docker runtime (Cloud Run, ECS, Fly.io, Kubernetes)
- **Public Gateway Port**: `7860` (Reverse Proxy with Bearer Token Auth on `/v1/systemone`)
- **Internal Inference**: `8001` (`strands-decider serve $DECIDER_MODEL --device cpu`)
- **Unauthenticated Health Checks**: `GET /ping`, `GET /health` (keep-warm and liveness)
- **Protected Endpoint**: `POST /v1/systemone` (`Authorization: Bearer <DECIDER_API_KEY>`)

## Deploying to Hugging Face Spaces

### Option 1: Git Push to HF Space
1. Create a new Space on [Hugging Face](https://huggingface.co/new-space) with **Docker** SDK and **Blank** template.
2. In the Space **Settings > Secrets**, add:
   - `DECIDER_API_KEY`: Secret bearer token required for client routing requests.
   - `DECIDER_MODEL` (optional): Default is `StrandsAgents/strands-decider-2B-qwen3.5-v1-2610`.
3. Clone the Space repo and sync this folder:
   ```bash
   git clone https://huggingface.co/spaces/<YOUR_ORG>/strands-decider-space
   cp -r services/decider-hf-space/* strands-decider-space/
   cd strands-decider-space
   git add .
   git commit -m "Deploy Strands Decider System-1 Server"
   git push origin main
   ```

### Option 2: Run via Docker Anywhere
```bash
cd services/decider-hf-space
docker build -t strands-decider-server .
docker run -p 7860:7860 -e DECIDER_API_KEY="my-secret-key" strands-decider-server
```

## Connecting Strands Clients
Set the environment variable in your Strands application environment:
```bash
export STRANDS_DECIDER_URL="https://<YOUR_ORG>-strands-decider-space.hf.space"
export STRANDS_DECIDER_API_KEY="my-secret-key"
```
The client router (`StrandsDeciderRouter`) will automatically send batched single-pass routing requests to this endpoint.
