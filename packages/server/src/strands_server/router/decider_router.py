# pyright: strict
"""15-Domain Single-Pass Mixture of Orchestrators (MoO) Strands Decider Router.

Executes one batched `POST /v1/systemone` forward pass containing all 15 parallel
`noul` domain questions plus 3 execution control questions:
- 15 Domains: meta, gov, devops, sec, device, research, bio, care, work, art, fin, omni, data, store, mem.
- 3 Execution Controls: devops_build_ownership, orchestration_mode, complexity_tier.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Final, Literal, Mapping, cast

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_DECIDER_URL: Final[str] = "https://iamronhit-strands-decider.hf.space"
ACTIVATION_THRESHOLD: Final[float] = 0.50

OrchestrationMode = Literal[
    "single_orchestrator",
    "a2a_multi_orchestrator_swarm",
    "codemode_chained_script",
    "devops_led_build",
]

ComplexityTier = Literal[
    "trivial",
    "standard",
    "complex",
    "critical_high_spend",
]


class DeciderQuestion(BaseModel):
    name: str
    type: Literal["noul", "choice", "score"]
    question: str
    options: list[str] | None = None


# 14 Domain noul Questions mapped 1:1 to FastMCP Namespaces & Tags
DOMAIN_QUESTIONS: Final[tuple[DeciderQuestion, ...]] = (
    DeciderQuestion(
        name="gov",
        type="noul",
        question=(
            "Does this task involve the persistent SQLite inventory, semantic version control, budget checks "
            "(`ApprovalGate`, `money_rules.json`), OpenTelemetry metrics, or Prefab UI spend/execution reporting?"
        ),
    ),
    DeciderQuestion(
        name="devops",
        type="noul",
        question=(
            "Does this task require writing/executing code, `devops_shell`, `devops_cron`, `devops_batch`, "
            "`python_repl`, `code_interpreter`, `npm`, environment management, or driving a technical build to completion?"
        ),
    ),
    DeciderQuestion(
        name="sec",
        type="noul",
        question=(
            "Does this task involve AppSec, vulnerability management, HackerOne (`strands_hackerone`), "
            "Cloudflare WAF/DDoS (`strands_cloudflare`), STRIDE threat modeling, or secret/code security auditing "
            "(`claude-security`, `vercel-firewall`)?"
        ),
    ),
    DeciderQuestion(
        name="device",
        type="noul",
        question=(
            "Does this task involve Android Debug Bridge (`strands_adb`), iOS simulators (`strands_ios`), "
            "physical microcontrollers (`cardputer-buddy`), or OS screen readers/locators (`screen_reader.py`)?"
        ),
    ),
    DeciderQuestion(
        name="research",
        type="noul",
        question=(
            "Does this task require live web search (`tavily`, `exa`), Bright Data scraping (`bright_data`), "
            "YouTube transcript extraction (`youtube`), local BM25 document retrieval (`retrieve`), or ArXiv/EuropePMC literature search?"
        ),
    ),
    DeciderQuestion(
        name="bio",
        type="noul",
        question=(
            "Does this task involve bioinformatics, genomics, or pharma databases (PubChem, ChEMBL, OpenFDA, ClinVar, "
            "GTEx, UniProt), AlphaFold structures, variant scoring, or RNA-seq analysis?"
        ),
    ),
    DeciderQuestion(
        name="care",
        type="noul",
        question=(
            "Does this task involve care coordination, clinical coverage (`cms-coverage-mcp-server`, `healthcare-mcp-public`), "
            "HL7/FHIR EHR parsing (`skills_ehr-data-parsing`), DICOM imaging (`dicom-processing`), claims, or prior authorization?"
        ),
    ),
    DeciderQuestion(
        name="work",
        type="noul",
        question=(
            "Does this task involve Google Workspace OAuth (`apps/google.py` — Gmail, Calendar, Drive, Docs, Sheets, Slides), "
            "PDF parsing (`pypdf`), Excel workbooks (`openpyxl`), local files (`file_read`, `file_write`), or `journal`?"
        ),
    ),
    DeciderQuestion(
        name="art",
        type="noul",
        question=(
            "Does this task involve 3D CAD mesh/slicing (`strands_cad`), image/video generation (`strands_diffusers`, "
            "Amazon Nova Reels), algorithmic audio (`strands_strudel`), resume/CV generation (`strands_rendercv`), or `diagram.py`?"
        ),
    ),
    DeciderQuestion(
        name="fin",
        type="noul",
        question=(
            "Does this task involve quantitative market data, crypto exchange order books/execution via CCXT (`strands_ccxt`), "
            "Web3 token standards (`strands_erc8004`), or `strands_bitchat`?"
        ),
    ),
    DeciderQuestion(
        name="omni",
        type="noul",
        question=(
            "Does this task require human messaging or telephony via Telegram (`strands_telegram`), Slack (`slack.py`), "
            "Telnyx SIP/SMS/voice, TTS (`speak`, `strands_omnivoice`), or external A2A networking (`a2a_client.py`)?"
        ),
    ),
    DeciderQuestion(
        name="data",
        type="noul",
        question=(
            "Does this task require relational SQL queries, SQLAlchemy/SQLGlot dialect translation and schema inspection "
            "(`strands_sql`), column lineage, `calculator.py`, or data recipes (`apps/recipes/`)?"
        ),
    ),
    DeciderQuestion(
        name="store",
        type="noul",
        question=(
            "Does this task require object storage (S3 via `use_aws.py`, GCS, local stores), FastMCP `FileUpload` for large "
            "binaries, or async key-value/Redis/encrypted storage (`runtime/storage.py`, `py-key-value-aio`)?"
        ),
    ),
    DeciderQuestion(
        name="mem",
        type="noul",
        question=(
            "Does this task require short-term session state (`memory.py`), long-term cognitive recall via Mem0 (`mem0_memory.py`) "
            "or `agent_core_memory.py`, or vector/document indexing (`mongodb_memory.py`, `elasticsearch_memory.py`)?"
        ),
    ),
)

# 3 Execution Control Questions
CONTROL_QUESTIONS: Final[tuple[DeciderQuestion, ...]] = (
    DeciderQuestion(
        name="devops_build_ownership",
        type="noul",
        question=(
            "Does this request involve coding, tool creation, or system implementation that requires the `devops` orchestrator "
            "to take ownership and build/test it to completion?"
        ),
    ),
    DeciderQuestion(
        name="requires_agent_genesis",
        type="noul",
        question=(
            "Does this task require synthesizing, configuring, or spawning a new specialized agent, "
            "multi-agent DAG formation, or promoting a fixture into domain storage?"
        ),
    ),
    DeciderQuestion(
        name="orchestration_mode",
        type="choice",
        question="What execution pattern should the Main Orchestrator use?",
        options=[
            "single_orchestrator",
            "a2a_multi_orchestrator_swarm",
            "codemode_chained_script",
            "devops_led_build",
        ],
    ),
    DeciderQuestion(
        name="complexity_tier",
        type="score",
        question="Rate the operational complexity and resource footprint of this request.",
        options=[
            "trivial",
            "standard",
            "complex",
            "critical_high_spend",
        ],
    ),
)

ALL_QUESTIONS: Final[tuple[DeciderQuestion, ...]] = DOMAIN_QUESTIONS + CONTROL_QUESTIONS


class RoutingDecision(BaseModel):
    """Output contract for the 15-domain Mixture of Orchestrators routing decision."""

    active_namespaces: list[str] = Field(
        ...,
        description="List of active FastMCP namespaces where noul >= 0.50",
    )
    scores: dict[str, float] = Field(
        ...,
        description="Normalized confidence scores for all 15 domains",
    )
    devops_build_ownership: bool = Field(
        ...,
        description="Whether devops holds ownership to drive technical build/code to completion",
    )
    requires_agent_genesis: bool = Field(
        default=False,
        description="Whether this request requires synthesizing, configuring, or spawning new agents/DAG formations",
    )
    orchestration_mode: OrchestrationMode = Field(
        ...,
        description="Execution pattern selected by the System-1 Decider",
    )
    complexity_tier: ComplexityTier = Field(
        ...,
        description="Operational complexity and spend tier",
    )
    codemode_tags: list[str] = Field(
        ...,
        description="Tags to automatically pass to CodeMode search(tags=...)",
    )
    raw_answers: dict[str, Any] = Field(
        default_factory=dict,
        description="Full raw answers returned by the Decider model",
    )


class StrandsDeciderRouter:
    """Async client that executes a single-pass POST /v1/systemone forward pass."""

    def __init__(
        self,
        decider_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 45.0,
    ) -> None:
        self.decider_url = (
            decider_url
            or os.environ.get("STRANDS_DECIDER_URL")
            or os.environ.get("DECIDER_URL")
            or DEFAULT_DECIDER_URL
        ).rstrip("/")
        self.api_key = (
            api_key
            or os.environ.get("STRANDS_DECIDER_API_KEY", "")
            or os.environ.get("DECIDER_API_KEY", "")
            or os.environ.get("HF_TOKEN", "")
        ).strip()
        self.timeout_seconds = timeout_seconds

    def build_systemone_questions_payload(self) -> dict[str, dict[str, Any]]:
        """Format ALL_QUESTIONS into the exact `strands_decider.schema.SystemOneRequest.questions` dict."""
        questions_dict: dict[str, dict[str, Any]] = {}
        for q in ALL_QUESTIONS:
            if q.type == "noul":
                questions_dict[q.name] = {
                    "type": "noul",
                    "instructions": q.question,
                }
            elif q.type == "choice":
                opts = q.options or []
                questions_dict[q.name] = {
                    "type": "choice",
                    "instructions": q.question,
                    "criteria": {opt: None for opt in opts},
                }
            elif q.type == "score":
                opts = q.options or []
                questions_dict[q.name] = {
                    "type": "score",
                    "instructions": q.question,
                    "criteria": list(opts),
                }
        return questions_dict

    async def route(self, state: str) -> RoutingDecision:
        """Evaluate task against all 14 domains + 4 controls in a single HTTP request."""
        payload: dict[str, Any] = {
            "state": state,
            "model": "strands-decider-latest",
            "questions": self.build_systemone_questions_payload(),
        }

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        answers: dict[str, Any] = {}
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(f"{self.decider_url}/v1/systemone", json=payload, headers=headers)
                if resp.status_code == 200:
                    resp_data: dict[str, Any] = resp.json()
                    raw_ans: object = resp_data.get("answers")
                    if isinstance(raw_ans, dict):
                        raw_dict: dict[object, object] = raw_ans  # pyright: ignore[reportUnknownVariableType]
                        for k, v in raw_dict.items():
                            answers[str(k)] = v
                else:
                    logger.warning("Decider server returned HTTP %d: %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.info("Decider HTTP call failed (%s). Evaluating with local native Decider heuristic.", exc)

        if not answers:
            answers = self._evaluate_native_heuristic(state)

        return self.build_decision(answers)

    def _evaluate_native_heuristic(self, state: str) -> dict[str, Any]:
        """Local deterministic fallback matching Decider model questions."""
        s = state.lower()
        answers: dict[str, Any] = {}

        keyword_patterns: Mapping[str, list[str]] = {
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

        for domain, kws in keyword_patterns.items():
            score = 0.05
            for kw in kws:
                if re.search(r"\b" + re.escape(kw) + r"\b", s):
                    score += 0.45
            answers[domain] = min(0.99, max(0.01, round(score, 2)))

        is_coding = any(k in s for k in ["implement", "code", "write", "build", "script", "debug", "fix", "test"])
        answers["devops_build_ownership"] = 0.95 if is_coding else 0.10

        is_genesis = any(k in s for k in ["spawn", "create agent", "synthesize agent", "formation", "fixture", "new agent", "build agent"])
        answers["requires_agent_genesis"] = 0.95 if is_genesis else 0.10

        if any(k in s for k in ["build", "implement", "create tool", "write script", "code"]):
            answers["orchestration_mode"] = "devops_led_build"
        elif any(k in s for k in ["swarm", "multi-agent", "team", "handoff"]):
            answers["orchestration_mode"] = "a2a_multi_orchestrator_swarm"
        elif any(k in s for k in ["chain", "pipeline", "sequential"]):
            answers["orchestration_mode"] = "codemode_chained_script"
        else:
            answers["orchestration_mode"] = "single_orchestrator"

        if any(k in s for k in ["critical", "high spend", "production", "million", "deploy all"]):
            answers["complexity_tier"] = "critical_high_spend"
        elif any(k in s for k in ["complex", "architecture", "multi", "pipeline"]):
            answers["complexity_tier"] = "complex"
        elif len(state.split()) > 20:
            answers["complexity_tier"] = "standard"
        else:
            answers["complexity_tier"] = "trivial"

        return answers

    @staticmethod
    def _extract_noul_float(val: object) -> float:
        if isinstance(val, Mapping):
            val_map = cast(Mapping[str, object], val)
            noul_val: object = val_map.get("noul", 0.0)
            try:
                return float(str(noul_val))
            except (ValueError, TypeError):
                return 0.0
        try:
            return float(str(val))
        except (ValueError, TypeError):
            return 0.0

    @staticmethod
    def _extract_choice_str(val: object, default: str) -> str:
        if isinstance(val, Mapping):
            val_map = cast(Mapping[str, object], val)
            choice_val: object = val_map.get("choice", default)
            return str(choice_val)
        return str(val) if val is not None else default

    @staticmethod
    def _extract_score_tier(val: object, default: str = "standard") -> str:
        tiers = ["trivial", "standard", "complex", "critical_high_spend"]
        if isinstance(val, Mapping):
            val_map = cast(Mapping[str, object], val)
            score_raw: object = val_map.get("score")
            if score_raw is not None:
                try:
                    idx = max(0, min(len(tiers) - 1, round(float(str(score_raw)))))
                    return tiers[idx]
                except (ValueError, TypeError):
                    pass
            return default
        if isinstance(val, (int, float)):
            idx = max(0, min(len(tiers) - 1, round(float(val))))
            return tiers[idx]
        return str(val) if val is not None else default

    def build_decision(self, answers: dict[str, Any]) -> RoutingDecision:
        scores: dict[str, float] = {}
        active_namespaces: list[str] = []

        for q in DOMAIN_QUESTIONS:
            raw_val: object = answers.get(q.name, 0.0)
            score = self._extract_noul_float(raw_val)
            scores[q.name] = score
            if score >= ACTIVATION_THRESHOLD:
                active_namespaces.append(q.name)

        if not active_namespaces:
            # Fallback to devops as default execution domain
            active_namespaces.append("devops")
            scores["devops"] = max(scores.get("devops", 0.0), 0.55)

        devops_own_score = self._extract_noul_float(answers.get("devops_build_ownership", 0.0))
        devops_build_ownership = devops_own_score >= ACTIVATION_THRESHOLD or "devops" in active_namespaces

        genesis_score = self._extract_noul_float(answers.get("requires_agent_genesis", 0.0))
        requires_agent_genesis = genesis_score >= ACTIVATION_THRESHOLD

        raw_mode = self._extract_choice_str(answers.get("orchestration_mode"), "single_orchestrator")
        mode: OrchestrationMode
        if raw_mode in ("single_orchestrator", "a2a_multi_orchestrator_swarm", "codemode_chained_script", "devops_led_build"):
            mode = raw_mode  # type: ignore[assignment]
        else:
            mode = "devops_led_build" if devops_build_ownership else "single_orchestrator"

        raw_tier = self._extract_score_tier(answers.get("complexity_tier"), "standard")
        tier: ComplexityTier
        if raw_tier in ("trivial", "standard", "complex", "critical_high_spend"):
            tier = raw_tier  # type: ignore[assignment]
        else:
            tier = "standard"

        return RoutingDecision(
            active_namespaces=active_namespaces,
            scores=scores,
            devops_build_ownership=devops_build_ownership,
            requires_agent_genesis=requires_agent_genesis,
            orchestration_mode=mode,
            complexity_tier=tier,
            codemode_tags=list(active_namespaces),
            raw_answers=answers,
        )


__all__ = [
    "ALL_QUESTIONS",
    "ComplexityTier",
    "CONTROL_QUESTIONS",
    "DeciderQuestion",
    "DOMAIN_QUESTIONS",
    "OrchestrationMode",
    "RoutingDecision",
    "StrandsDeciderRouter",
]
