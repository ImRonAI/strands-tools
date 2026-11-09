# pyright: strict
"""Persistent SQLite Inventory & Versioning Engine for User/Agent Artifacts & Fixtures (CAT-116).

Maintains a versioned catalog of all created agents, graphs, workflows, swarms, and
promoted tool fixtures with PEP 440 semantic versioning (`VersionSpec`).
"""

from __future__ import annotations

from datetime import datetime, timezone
import difflib
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Final, Literal, cast

from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH: Final[Path] = (
    Path(__file__).resolve().parents[5] / ".agents" / "inventory.db"
)

ArtifactType = Literal["agent", "graph", "workflow", "swarm", "utcp", "fixture"]
ArtifactStatus = Literal["draft", "active", "archived", "deprecated"]


class ArtifactRecord(BaseModel):
    id: str = Field(..., description="Unique artifact identifier")
    name: str = Field(..., description="Human-readable name")
    version: str = Field(default="1.0.0", description="PEP 440 semver string")
    artifact_type: ArtifactType = Field(default="graph", description="Type of artifact")
    target_namespace: str = Field(default="meta", description="FastMCP target namespace (e.g. care, work, meta)")
    tool_name: str = Field(..., description="Registered tool name within namespace")
    author: str = Field(default="agent", description="Creator identity (user, agent, main_orchestrator)")
    status: ArtifactStatus = Field(default="active", description="Lifecycle status")
    description: str = Field(default="", description="Tool/Artifact description for LLM discovery")
    topology: dict[str, Any] = Field(default_factory=dict, description="Topology graph/config dict")
    input_schema: dict[str, Any] = Field(default_factory=dict, description="JSON Schema for tool parameters")
    output_schema: dict[str, Any] = Field(default_factory=dict, description="JSON Schema for return values")
    parent_version: str | None = Field(default=None, description="Previous version lineage")
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def domain(self) -> str:
        """Alias for target_namespace representing the domain ownership."""
        return self.target_namespace


class InventoryEngine:
    """Thread-safe SQLite inventory and semantic versioning store."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is None:
            self.db_path = DEFAULT_DB_PATH
        elif str(db_path) == ":memory:":
            self.db_path = Path(":memory:")
        else:
            self.db_path = Path(db_path)

        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    target_namespace TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    author TEXT NOT NULL,
                    status TEXT NOT NULL,
                    description TEXT NOT NULL,
                    topology_json TEXT NOT NULL,
                    input_schema_json TEXT NOT NULL,
                    output_schema_json TEXT NOT NULL,
                    parent_version TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (id, version)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_artifacts_status ON artifacts(status);
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_artifacts_namespace ON artifacts(target_namespace);
                """
            )
            conn.commit()

    @staticmethod
    def _validate_semver(version: str) -> None:
        try:
            Version(version)
        except InvalidVersion as exc:
            raise ValueError(f"Invalid PEP 440 semantic version '{version}': {exc}") from exc

    def save_artifact(self, record: ArtifactRecord) -> ArtifactRecord:
        """Upsert an artifact version in the inventory."""
        self._validate_semver(record.version)
        now_iso = datetime.now(timezone.utc).isoformat()
        record_copy = record.model_copy(update={"updated_at": now_iso})

        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO artifacts (
                    id, name, version, artifact_type, target_namespace, tool_name,
                    author, status, description, topology_json, input_schema_json,
                    output_schema_json, parent_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_copy.id,
                    record_copy.name,
                    record_copy.version,
                    record_copy.artifact_type,
                    record_copy.target_namespace,
                    record_copy.tool_name,
                    record_copy.author,
                    record_copy.status,
                    record_copy.description,
                    json.dumps(record_copy.topology),
                    json.dumps(record_copy.input_schema),
                    json.dumps(record_copy.output_schema),
                    record_copy.parent_version,
                    record_copy.created_at,
                    record_copy.updated_at,
                ),
            )
            conn.commit()

        logger.info("Saved artifact '%s' (v%s) in namespace '%s'", record_copy.id, record_copy.version, record_copy.target_namespace)
        return record_copy

    def get_artifact(self, artifact_id: str, version: str | None = None) -> ArtifactRecord | None:
        """Retrieve an artifact by ID, returning the highest version if version=None."""
        with self._get_connection() as conn:
            if version is not None:
                cursor = conn.execute(
                    "SELECT * FROM artifacts WHERE id = ? AND version = ?",
                    (artifact_id, version),
                )
                row = cursor.fetchone()
                return self._row_to_record(row) if row else None

            cursor = conn.execute(
                "SELECT * FROM artifacts WHERE id = ?",
                (artifact_id,),
            )
            rows = cursor.fetchall()
            if not rows:
                return None

            records = [self._row_to_record(r) for r in rows]
            # Sort by parsed PEP 440 version descending
            records.sort(key=lambda r: Version(r.version), reverse=True)
            return records[0]

    def list_artifacts(
        self,
        artifact_type: ArtifactType | None = None,
        target_namespace: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> list[ArtifactRecord]:
        """List artifacts with optional filtering."""
        query = "SELECT * FROM artifacts WHERE 1=1"
        params: list[str] = []

        if artifact_type is not None:
            query += " AND artifact_type = ?"
            params.append(artifact_type)
        if target_namespace is not None:
            query += " AND target_namespace = ?"
            params.append(target_namespace)
        if status is not None:
            query += " AND status = ?"
            params.append(status)

        query += " ORDER BY id ASC, created_at DESC"

        with self._get_connection() as conn:
            cursor = conn.execute(query, tuple(params))
            return [self._row_to_record(r) for r in cursor.fetchall()]

    def list_domain_artifacts(
        self,
        domain: str,
        artifact_type: ArtifactType | None = None,
        status: ArtifactStatus | None = None,
    ) -> list[ArtifactRecord]:
        """List artifacts scoped specifically to a domain."""
        return self.list_artifacts(
            artifact_type=artifact_type,
            target_namespace=domain,
            status=status,
        )

    def get_domain_artifact(
        self,
        domain: str,
        name_or_id: str,
        version: str | None = None,
    ) -> ArtifactRecord | None:
        """Retrieve a domain-scoped artifact by ID or name."""
        record = self.get_artifact(name_or_id, version)
        if record is not None and record.target_namespace == domain:
            return record

        # Fallback search by name within domain
        all_domain = self.list_domain_artifacts(domain)
        matching = [r for r in all_domain if r.name == name_or_id or r.tool_name == name_or_id]
        if not matching:
            return None
        if version is not None:
            matching = [r for r in matching if r.version == version]
            return matching[0] if matching else None

        matching.sort(key=lambda r: Version(r.version), reverse=True)
        return matching[0]

    def search_domain_artifacts(
        self,
        domain: str,
        query: str | None = None,
        artifact_type: ArtifactType | None = None,
    ) -> list[ArtifactRecord]:
        """Search domain artifacts by keyword in id, name, tool_name, or description."""
        domain_records = self.list_domain_artifacts(domain, artifact_type=artifact_type)
        if not query or not query.strip():
            return domain_records

        q = query.lower().strip()
        return [
            r for r in domain_records
            if q in r.id.lower()
            or q in r.name.lower()
            or q in r.tool_name.lower()
            or q in r.description.lower()
        ]

    def get_active_fixtures(self) -> list[ArtifactRecord]:
        """Return all active fixtures to re-mount onto FastMCP servers on boot."""
        return self.list_artifacts(status="active")

    def branch(
        self,
        source_id: str,
        source_version: str,
        new_version: str,
        new_id: str | None = None,
        author: str = "agent",
    ) -> ArtifactRecord:
        """Create a new version branch of an existing artifact."""
        source = self.get_artifact(source_id, source_version)
        if source is None:
            raise KeyError(f"Source artifact '{source_id}' v{source_version} not found.")

        self._validate_semver(new_version)
        now_iso = datetime.now(timezone.utc).isoformat()

        target_id = new_id or source_id
        branched = ArtifactRecord(
            id=target_id,
            name=source.name,
            version=new_version,
            artifact_type=source.artifact_type,
            target_namespace=source.target_namespace,
            tool_name=source.tool_name,
            author=author,
            status="draft",
            description=source.description,
            topology=dict(source.topology),
            input_schema=dict(source.input_schema),
            output_schema=dict(source.output_schema),
            parent_version=source.version,
            created_at=now_iso,
            updated_at=now_iso,
        )
        return self.save_artifact(branched)

    def promote(self, artifact_id: str, version: str, target_status: ArtifactStatus = "active") -> ArtifactRecord:
        """Promote an artifact version to active status and archive older active versions."""
        target = self.get_artifact(artifact_id, version)
        if target is None:
            raise KeyError(f"Artifact '{artifact_id}' v{version} not found.")

        with self._get_connection() as conn:
            if target_status == "active":
                # Demote other active versions of the same artifact to archived
                conn.execute(
                    "UPDATE artifacts SET status = 'archived', updated_at = ? WHERE id = ? AND version != ? AND status = 'active'",
                    (datetime.now(timezone.utc).isoformat(), artifact_id, version),
                )
            conn.execute(
                "UPDATE artifacts SET status = ?, updated_at = ? WHERE id = ? AND version = ?",
                (target_status, datetime.now(timezone.utc).isoformat(), artifact_id, version),
            )
            conn.commit()

        updated = self.get_artifact(artifact_id, version)
        if updated is None:
            raise RuntimeError(f"Failed to reload promoted artifact '{artifact_id}'")
        return updated

    def rollback(self, artifact_id: str, target_version: str) -> ArtifactRecord:
        """Rollback active status to a specified prior version."""
        return self.promote(artifact_id, target_version, target_status="active")

    def diff(self, artifact_id: str, v1: str, v2: str) -> dict[str, Any]:
        """Compute textual line diff between two versions of an artifact topology."""
        rec1 = self.get_artifact(artifact_id, v1)
        if rec1 is None:
            raise KeyError(f"Artifact '{artifact_id}' v{v1} not found.")
        rec2 = self.get_artifact(artifact_id, v2)
        if rec2 is None:
            raise KeyError(f"Artifact '{artifact_id}' v{v2} not found.")

        str1 = json.dumps(rec1.topology, indent=2, sort_keys=True)
        str2 = json.dumps(rec2.topology, indent=2, sort_keys=True)

        diff_lines = list(
            difflib.unified_diff(
                str1.splitlines(),
                str2.splitlines(),
                fromfile=f"{artifact_id}:v{v1}",
                tofile=f"{artifact_id}:v{v2}",
                lineterm="",
            )
        )
        return {
            "artifact_id": artifact_id,
            "v1": v1,
            "v2": v2,
            "has_changes": bool(diff_lines),
            "diff": "\n".join(diff_lines),
        }

    def _row_to_record(self, row: sqlite3.Row) -> ArtifactRecord:
        topology_raw: object = json.loads(str(row["topology_json"]))
        input_schema_raw: object = json.loads(str(row["input_schema_json"]))
        output_schema_raw: object = json.loads(str(row["output_schema_json"]))

        top_dict = cast(dict[str, Any], topology_raw) if isinstance(topology_raw, dict) else {}
        inp_dict = cast(dict[str, Any], input_schema_raw) if isinstance(input_schema_raw, dict) else {}
        out_dict = cast(dict[str, Any], output_schema_raw) if isinstance(output_schema_raw, dict) else {}

        return ArtifactRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            version=str(row["version"]),
            artifact_type=str(row["artifact_type"]),  # type: ignore[assignment]
            target_namespace=str(row["target_namespace"]),
            tool_name=str(row["tool_name"]),
            author=str(row["author"]),
            status=str(row["status"]),  # type: ignore[assignment]
            description=str(row["description"]),
            topology=top_dict,
            input_schema=inp_dict,
            output_schema=out_dict,
            parent_version=str(row["parent_version"]) if row["parent_version"] is not None else None,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )


__all__ = [
    "ArtifactRecord",
    "ArtifactStatus",
    "ArtifactType",
    "DEFAULT_DB_PATH",
    "InventoryEngine",
]
