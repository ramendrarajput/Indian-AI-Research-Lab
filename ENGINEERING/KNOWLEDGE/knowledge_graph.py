"""Project BRAHMA M5: source-backed, domain-neutral knowledge graph.

This module is deliberately separate from MemoryEngine:
- Memory preserves records and experiences.
- KnowledgeGraph stores typed entities and claims with provenance.
- Reasoners consume graph queries; this module does not perform inference.

The initial backend is SQLite so the contract is executable without adding a
new service dependency. All writes are parameterized and transactions are
committed atomically.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


def _utc_iso(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    source_id: str
    source_type: str
    uri: str
    title: str
    content_hash: str
    observed_at: datetime
    trust_level: str = "unverified"

    def __post_init__(self) -> None:
        for name in ("source_id", "source_type", "uri", "title", "content_hash", "trust_level"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        if len(self.content_hash) != 64:
            raise ValueError("content_hash must be a SHA-256 hex digest.")
        try:
            int(self.content_hash, 16)
        except ValueError as exc:
            raise ValueError("content_hash must be hexadecimal.") from exc
        _utc_iso(self.observed_at)


@dataclass(frozen=True, slots=True)
class KnowledgeConcept:
    concept_id: str
    domain: str
    concept_type: str
    label: str
    description: str = ""
    attributes: dict | None = None

    def __post_init__(self) -> None:
        for name in ("concept_id", "domain", "concept_type", "label"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        if self.attributes is not None and not isinstance(self.attributes, dict):
            raise TypeError("attributes must be a dictionary or None.")


@dataclass(frozen=True, slots=True)
class KnowledgeRelation:
    relation_id: str
    subject_id: str
    predicate: str
    object_id: str
    source_id: str
    confidence: float = 1.0
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("relation_id", "subject_id", "predicate", "object_id", "source_id"):
            object.__setattr__(self, name, _required_text(getattr(self, name), name))
        if isinstance(self.confidence, bool) or not isinstance(self.confidence, (int, float)) or not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1.")
        if self.valid_from is not None:
            _utc_iso(self.valid_from)
        if self.valid_until is not None:
            _utc_iso(self.valid_until)
        if self.valid_from and self.valid_until and self.valid_until < self.valid_from:
            raise ValueError("valid_until cannot precede valid_from.")


class SQLiteKnowledgeGraph:
    """Persistent graph with explicit source provenance for every relation."""

    def __init__(self, database: str | Path = "knowledge_graph.db") -> None:
        self.database = str(database)
        self._connection = sqlite3.connect(self.database, timeout=10.0)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 10000")
        schema_version = self._connection.execute("PRAGMA user_version").fetchone()[0]
        if schema_version > 1:
            self._connection.close()
            raise RuntimeError(f"Unsupported Knowledge Graph schema version: {schema_version}")
        self._create_schema()
        self._connection.execute("PRAGMA user_version = 1")

    def _create_schema(self) -> None:
        with self._connection:
            self._connection.executescript("""
                CREATE TABLE IF NOT EXISTS knowledge_sources (
                    source_id TEXT PRIMARY KEY,
                    source_type TEXT NOT NULL,
                    uri TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    trust_level TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS knowledge_concepts (
                    concept_id TEXT PRIMARY KEY,
                    domain TEXT NOT NULL,
                    concept_type TEXT NOT NULL,
                    label TEXT NOT NULL,
                    description TEXT NOT NULL,
                    attributes_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_concepts_domain_type
                    ON knowledge_concepts(domain, concept_type);
                CREATE TABLE IF NOT EXISTS knowledge_relations (
                    relation_id TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL REFERENCES knowledge_concepts(concept_id),
                    predicate TEXT NOT NULL,
                    object_id TEXT NOT NULL REFERENCES knowledge_concepts(concept_id),
                    source_id TEXT NOT NULL REFERENCES knowledge_sources(source_id),
                    confidence REAL NOT NULL CHECK(confidence >= 0 AND confidence <= 1),
                    valid_from TEXT,
                    valid_until TEXT,
                    CHECK(valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from)
                );
                CREATE INDEX IF NOT EXISTS idx_relations_subject
                    ON knowledge_relations(subject_id, predicate);
                CREATE INDEX IF NOT EXISTS idx_relations_object
                    ON knowledge_relations(object_id, predicate);
                CREATE TABLE IF NOT EXISTS knowledge_evidence (
                    evidence_id TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL,
                    source_id TEXT NOT NULL REFERENCES knowledge_sources(source_id),
                    excerpt_sha256 TEXT NOT NULL,
                    stance TEXT NOT NULL CHECK(stance IN ('supports', 'refutes', 'context')),
                    confidence REAL NOT NULL CHECK(confidence >= 0 AND confidence <= 1),
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_evidence_subject
                    ON knowledge_evidence(subject_id, stance, evidence_id);
                CREATE TRIGGER IF NOT EXISTS trg_evidence_subject_insert
                BEFORE INSERT ON knowledge_evidence
                WHEN NOT EXISTS (
                    SELECT 1 FROM knowledge_concepts WHERE concept_id=NEW.subject_id
                    UNION ALL
                    SELECT 1 FROM knowledge_relations WHERE relation_id=NEW.subject_id
                )
                BEGIN
                    SELECT RAISE(ABORT, 'evidence subject must exist');
                END;
                CREATE TRIGGER IF NOT EXISTS trg_evidence_immutable_update
                BEFORE UPDATE ON knowledge_evidence
                BEGIN
                    SELECT RAISE(ABORT, 'evidence records are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS trg_evidence_immutable_delete
                BEFORE DELETE ON knowledge_evidence
                BEGIN
                    SELECT RAISE(ABORT, 'evidence records are append-only');
                END;
            """)

    def add_source(self, source: KnowledgeSource) -> None:
        if not isinstance(source, KnowledgeSource):
            raise TypeError("source must be a KnowledgeSource.")
        with self._connection:
            self._connection.execute("""
                INSERT INTO knowledge_sources
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    source_type=excluded.source_type, uri=excluded.uri,
                    title=excluded.title, content_hash=excluded.content_hash,
                    observed_at=excluded.observed_at, trust_level=excluded.trust_level
            """, (source.source_id, source.source_type, source.uri, source.title,
                  source.content_hash, _utc_iso(source.observed_at), source.trust_level))

    def add_concept(self, concept: KnowledgeConcept) -> None:
        if not isinstance(concept, KnowledgeConcept):
            raise TypeError("concept must be a KnowledgeConcept.")
        with self._connection:
            self._connection.execute("""
                INSERT INTO knowledge_concepts VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(concept_id) DO UPDATE SET
                    domain=excluded.domain, concept_type=excluded.concept_type,
                    label=excluded.label, description=excluded.description,
                    attributes_json=excluded.attributes_json
            """, (concept.concept_id, concept.domain, concept.concept_type,
                  concept.label, concept.description,
                  json.dumps(concept.attributes or {}, sort_keys=True, ensure_ascii=False)))

    def add_relation(self, relation: KnowledgeRelation) -> None:
        if not isinstance(relation, KnowledgeRelation):
            raise TypeError("relation must be a KnowledgeRelation.")
        with self._connection:
            self._connection.execute("""
                INSERT INTO knowledge_relations VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (relation.relation_id, relation.subject_id, relation.predicate,
                  relation.object_id, relation.source_id, float(relation.confidence),
                  _utc_iso(relation.valid_from) if relation.valid_from else None,
                  _utc_iso(relation.valid_until) if relation.valid_until else None))

    def get_source(self, source_id: str) -> dict | None:
        """Return source metadata for integrity and freshness assessment."""
        source_id = _required_text(source_id, "source_id")
        row = self._connection.execute(
            "SELECT * FROM knowledge_sources WHERE source_id=?", (source_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def get_concept(self, concept_id: str) -> dict | None:
        row = self._connection.execute(
            "SELECT * FROM knowledge_concepts WHERE concept_id=?", (concept_id,)
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["attributes"] = json.loads(result.pop("attributes_json"))
        return result

    def relations_from(self, concept_id: str, predicate: str | None = None) -> list[dict]:
        if predicate is None:
            rows = self._connection.execute(
                "SELECT * FROM knowledge_relations WHERE subject_id=? ORDER BY relation_id",
                (concept_id,),
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT * FROM knowledge_relations WHERE subject_id=? AND predicate=? ORDER BY relation_id",
                (concept_id, predicate),
            ).fetchall()
        return [dict(row) for row in rows]

    def bounded_traversal(
        self,
        start_concept_id: str,
        *,
        max_depth: int = 2,
        max_nodes: int = 100,
    ) -> list[dict]:
        """Return a deterministic breadth-first traversal of outgoing edges.

        The root is included at depth 0. Each discovered concept is returned
        once, with the relation that first reached it. Both depth and node
        count are hard limits; this method never performs inference.
        """
        start_concept_id = _required_text(start_concept_id, "start_concept_id")
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 0 <= max_depth <= 8:
            raise ValueError("max_depth must be an integer between 0 and 8.")
        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or not 1 <= max_nodes <= 500:
            raise ValueError("max_nodes must be an integer between 1 and 500.")

        root = self.get_concept(start_concept_id)
        if root is None:
            raise KeyError(f"Unknown start concept: {start_concept_id}")

        results = [{"depth": 0, "concept": root, "via_relation": None}]
        visited = {start_concept_id}
        frontier = [(start_concept_id, 0)]

        while frontier and len(results) < max_nodes:
            concept_id, depth = frontier.pop(0)
            if depth >= max_depth:
                continue
            for relation in self.relations_from(concept_id):
                target_id = relation["object_id"]
                if target_id in visited:
                    continue
                target = self.get_concept(target_id)
                if target is None:
                    # Foreign keys should make this impossible; fail closed if
                    # the database was modified outside this repository API.
                    raise RuntimeError(f"Knowledge relation points to missing concept: {target_id}")
                visited.add(target_id)
                results.append({
                    "depth": depth + 1,
                    "concept": target,
                    "via_relation": relation,
                })
                if len(results) >= max_nodes:
                    break
                frontier.append((target_id, depth + 1))
        return results

    def add_evidence(
        self,
        *,
        evidence_id: str,
        subject_id: str,
        source_id: str,
        excerpt_sha256: str,
        stance: str = "supports",
        confidence: float = 1.0,
        created_at: datetime | None = None,
    ) -> None:
        """Persist source-linked evidence for an existing concept or relation.

        Evidence IDs are immutable: replaying an identical record is
        idempotent, while reusing an ID for different content is rejected.
        """
        for name, value in (("evidence_id", evidence_id), ("subject_id", subject_id),
                            ("source_id", source_id), ("excerpt_sha256", excerpt_sha256)):
            _required_text(value, name)
        if len(excerpt_sha256) != 64:
            raise ValueError("excerpt_sha256 must be a SHA-256 hex digest.")
        try:
            int(excerpt_sha256, 16)
        except ValueError as exc:
            raise ValueError("excerpt_sha256 must be hexadecimal.") from exc
        if stance not in {"supports", "refutes", "context"}:
            raise ValueError("stance must be supports, refutes, or context.")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1.")
        timestamp = _utc_iso(created_at or datetime.now(timezone.utc))
        if self.get_concept(subject_id) is None:
            exists = self._connection.execute(
                "SELECT 1 FROM knowledge_relations WHERE relation_id=?", (subject_id,)
            ).fetchone()
            if exists is None:
                raise KeyError(f"Unknown evidence subject: {subject_id}")
        payload = (evidence_id, subject_id, source_id, excerpt_sha256, stance, float(confidence), timestamp)
        with self._connection:
            current = self._connection.execute(
                "SELECT * FROM knowledge_evidence WHERE evidence_id=?", (evidence_id,)
            ).fetchone()
            if current is not None:
                if tuple(current) != payload:
                    raise ValueError("Evidence IDs are immutable and cannot be reused.")
                return
            self._connection.execute(
                "INSERT INTO knowledge_evidence VALUES (?, ?, ?, ?, ?, ?, ?)", payload
            )

    def evidence_report(self, subject_id: str) -> dict:
        """Return source-linked evidence counts without producing a truth score."""
        subject_id = _required_text(subject_id, "subject_id")
        counts = {"supports": 0, "refutes": 0, "context": 0}
        rows = self._connection.execute("""
            SELECT e.evidence_id, e.source_id, s.trust_level, e.excerpt_sha256,
                   e.stance, e.confidence, e.created_at
            FROM knowledge_evidence e
            JOIN knowledge_sources s ON s.source_id=e.source_id
            WHERE e.subject_id=?
            ORDER BY e.evidence_id
        """, (subject_id,)).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            counts[item["stance"]] += 1
            items.append(item)
        return {
            "subject_id": subject_id,
            "counts_by_stance": counts,
            "has_disagreement": counts["supports"] > 0 and counts["refutes"] > 0,
            "items": items,
        }

    def evidence_assessment(self, subject_id: str) -> dict:
        """Classify evidence coverage without determining truth or inferring."""
        from ENGINEERING.KNOWLEDGE.evidence_assessment import assess_evidence_report
        return assess_evidence_report(self.evidence_report(subject_id))

    def evidence_context(
        self, start_concept_id: str, *, max_depth: int = 2, max_nodes: int = 100,
    ) -> dict:
        """Return bounded graph context with source-linked evidence per concept.

        This is retrieval, not inference: support/refute/context records remain
        separate and no aggregate truth score is calculated.
        """
        neighborhood = self.bounded_traversal(
            start_concept_id, max_depth=max_depth, max_nodes=max_nodes
        )
        items = []
        for entry in neighborhood:
            concept = entry["concept"]
            items.append({
                "depth": entry["depth"],
                "concept": concept,
                "via_relation": entry["via_relation"],
                "evidence": self.evidence_report(concept["concept_id"]),
            })
        return {
            "start_concept_id": start_concept_id,
            "items": items,
            "has_any_disagreement": any(
                item["evidence"]["has_disagreement"] for item in items
            ),
            "inference_performed": False,
        }

    def concepts_in_domain(self, domain: str) -> list[dict]:
        rows = self._connection.execute(
            "SELECT * FROM knowledge_concepts WHERE domain=? ORDER BY concept_id",
            (_required_text(domain, "domain"),),
        ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["attributes"] = json.loads(item.pop("attributes_json"))
            results.append(item)
        return results

    def verify_integrity(self) -> dict:
        """Check relational and provenance integrity without modifying records."""
        errors: list[str] = []
        foreign_key_issues = self._connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_issues:
            errors.append(f"foreign_key_violations:{len(foreign_key_issues)}")

        for row in self._connection.execute(
            "SELECT source_id, content_hash FROM knowledge_sources ORDER BY source_id"
        ):
            digest = row["content_hash"]
            valid_hash = isinstance(digest, str) and len(digest) == 64
            if valid_hash:
                try:
                    int(digest, 16)
                except ValueError:
                    valid_hash = False
            if not valid_hash:
                errors.append(f"invalid_source_hash:{row['source_id']}")

        for row in self._connection.execute(
            "SELECT evidence_id, subject_id, excerpt_sha256, created_at FROM knowledge_evidence ORDER BY evidence_id"
        ):
            digest = row["excerpt_sha256"]
            valid_hash = isinstance(digest, str) and len(digest) == 64
            if valid_hash:
                try:
                    int(digest, 16)
                except ValueError:
                    valid_hash = False
            if not valid_hash:
                errors.append(f"invalid_evidence_hash:{row['evidence_id']}")
            subject_exists = self._connection.execute(
                "SELECT 1 FROM knowledge_concepts WHERE concept_id=? UNION ALL "
                "SELECT 1 FROM knowledge_relations WHERE relation_id=? LIMIT 1",
                (row["subject_id"], row["subject_id"]),
            ).fetchone()
            if subject_exists is None:
                errors.append(f"missing_evidence_subject:{row['evidence_id']}")
            try:
                datetime.fromisoformat(row["created_at"])
            except (TypeError, ValueError):
                errors.append(f"invalid_evidence_timestamp:{row['evidence_id']}")

        return {"ok": not errors, "schema_version": self._connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0], "errors": errors}

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "SQLiteKnowledgeGraph":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
