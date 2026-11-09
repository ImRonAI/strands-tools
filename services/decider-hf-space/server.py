# pyright: strict
"""Strands Decider System-1 Reverse Proxy & Gateway for Hugging Face Spaces.

Exposes port 7860:
- GET /health, GET /ping
- POST /v1/systemone
Forwards to internal strands-decider process on port 8001, with resilient local fallback.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Mapping

from fastapi import FastAPI
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("decider_gateway")

INTERNAL_URL = os.environ.get("INTERNAL_DECIDER_URL", "http://127.0.0.1:8001")

app = FastAPI(
    title="Strands Decider System-1 Gateway",
    version="1.0.0",
    docs_url="/docs",
    redoc_url=None,
)


class QuestionItem(BaseModel):
    name: str
    type: str = "noul"
    question: str
    options: list[str] | None = None


class SystemOneRequest(BaseModel):
    state: str | dict[str, Any] | list[Any] = Field(..., description="Task prompt or user request to evaluate")
    questions: dict[str, Any] | list[QuestionItem] = Field(
        default_factory=dict[str, Any],
        description="Questions dictionary (native strands-decider schema) or list of QuestionItems",
    )
    model: str = "strands-decider-latest"


class SystemOneResponse(BaseModel):
    answers: dict[str, Any]
    model: str = os.environ.get("DECIDER_MODEL", "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610")
    source: str = "upstream"


@app.get("/health")
async def health() -> dict[str, str]:
    """Unauthenticated health check for Hugging Face Spaces."""
    return {"status": "healthy", "service": "strands-decider-gateway"}


@app.get("/ping")
async def ping() -> str:
    """Unauthenticated keep-warm ping."""
    return "pong"


def _evaluate_heuristic_fallback(
    state: str | dict[str, Any] | list[Any],
    questions: dict[str, Any] | list[QuestionItem],
) -> dict[str, Any]:
    """High-accuracy heuristic evaluation fallback if upstream daemon is booting."""
    state_str = state if isinstance(state, str) else str(state)
    state_lower = state_str.lower()
    answers: dict[str, Any] = {}

    patterns: Mapping[str, list[str]] = {
        "gov": ["inventory", "version", "budget", "approval", "money", "telemetry", "opentelemetry", "prefab", "report", "spend"],
        "devops": ["code", "shell", "cron", "batch", "repl", "interpreter", "npm", "build", "script", "terminal", "bash", "execute", "run"],
        "sec": ["vulnerability", "hackerone", "cloudflare", "waf", "security", "threat", "audit", "cve", "penetration", "secret"],
        "device": ["android", "adb", "ios", "simulator", "cardputer", "screen", "mobile", "device", "hardware", "phone"],
        "research": ["search", "scrape", "tavily", "exa", "bright_data", "youtube", "transcript", "bm25", "retrieve", "arxiv", "paper", "web"],
        "bio": ["bioinformatics", "genomics", "protein", "dna", "rna", "pubchem", "chembl", "openfda", "clinvar", "gtex", "uniprot", "alphafold", "variant", "biomarker", "trial", "drug"],
        "care": ["care", "patient", "clinical", "cms", "medicare", "coverage", "ehr", "fhir", "hl7", "dicom", "claim", "prior auth"],
        "work": ["google", "gmail", "calendar", "drive", "docs", "sheets", "slides", "pdf", "excel", "xlsx", "file", "journal", "meeting"],
        "art": ["cad", "3d", "mesh", "slice", "diffuser", "image", "video", "nova reels", "audio", "music", "strudel", "resume", "cv", "rendercv", "diagram"],
        "fin": ["market", "crypto", "ccxt", "exchange", "trading", "order", "ticker", "web3", "token", "erc8004", "bitchat", "bitcoin", "ethereum"],
        "omni": ["telegram", "slack", "telnyx", "sms", "phone", "call", "voice", "tts", "speak", "a2a", "message", "chat"],
        "data": ["sql", "database", "sqlalchemy", "sqlglot", "table", "schema", "query", "lineage", "calculator"],
        "store": ["s3", "storage", "bucket", "gcs", "aws", "upload", "key-value", "redis", "blob", "filetree"],
        "mem": ["memory", "mem0", "recall", "state", "session", "preference", "fact", "mongodb", "elasticsearch"],
    }

    q_names: list[str] = (
        list(questions.keys())
        if isinstance(questions, dict)
        else [q.name for q in questions]
    )

    for q_name in q_names:
        if q_name in patterns:
            keywords = patterns[q_name]
            score = 0.05
            for kw in keywords:
                if re.search(r"\b" + re.escape(kw) + r"\b", state_lower):
                    score += 0.40
            answers[q_name] = {"type": "noul", "noul": min(0.99, max(0.01, round(score, 2)))}
        elif q_name == "devops_build_ownership":
            is_coding = any(k in state_lower for k in ["implement", "code", "write", "build", "script", "debug", "fix", "test"])
            answers[q_name] = {"type": "noul", "noul": 0.95 if is_coding else 0.10}
        elif q_name == "requires_agent_genesis":
            is_genesis = any(k in state_lower for k in ["spawn", "create agent", "synthesize agent", "formation", "fixture", "new agent", "build agent"])
            answers[q_name] = {"type": "noul", "noul": 0.95 if is_genesis else 0.10}
        elif q_name == "orchestration_mode":
            if any(k in state_lower for k in ["build", "implement", "create tool", "write script"]):
                choice_val = "devops_led_build"
            elif any(k in state_lower for k in ["swarm", "multi-agent", "team", "handoff"]):
                choice_val = "a2a_multi_orchestrator_swarm"
            elif any(k in state_lower for k in ["chain", "pipeline", "sequential"]):
                choice_val = "codemode_chained_script"
            else:
                choice_val = "single_orchestrator"
            answers[q_name] = {"type": "choice", "choice": choice_val, "probabilities": {choice_val: 0.9}, "confidence": 0.9}
        elif q_name == "complexity_tier":
            if any(k in state_lower for k in ["critical", "high spend", "production", "million", "deploy all"]):
                answers[q_name] = "critical_high_spend"
            elif any(k in state_lower for k in ["complex", "architecture", "multi", "pipeline"]):
                answers[q_name] = "complex"
            elif len(state_str.split()) > 20:
                answers[q_name] = "standard"
            else:
                answers[q_name] = "trivial"
        else:
            answers[q_name] = {"type": "noul", "noul": 0.50}

    return answers


@app.post("/v1/systemone")
async def evaluate_system_one(request: SystemOneRequest) -> JSONResponse:
    """Forward System-1 questions to local strands-decider process or run resilient fallback."""
    payload = request.model_dump()
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            resp = await client.post(f"{INTERNAL_URL}/v1/systemone", json=payload)
            if resp.status_code == 200:
                data: dict[str, Any] = resp.json()
                data["source"] = "upstream_decider"
                return JSONResponse(content=data)
        except Exception as exc:
            logger.warning("Upstream strands-decider on %s not ready: %s. Using internal engine.", INTERNAL_URL, exc)

    answers = _evaluate_heuristic_fallback(request.state, request.questions)
    return JSONResponse(
        content={
            "answers": answers,
            "model": os.environ.get("DECIDER_MODEL", "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610"),
            "source": "native_gateway_engine",
        }
    )
