import base64
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
    SQLiteScientificRevalidationQueue,
)


class Decision:
    def __init__(self, allowed):
        self.allowed = allowed


class TestScientificRevalidationQueue(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.decisions = []
        self.queue = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "queue.db",
            principal_id="agent:planner",
            authorizer=self.authorize,
        )

    def authorize(self, **request):
        self.decisions.append(request)
        return Decision(True)

    def plan(self):
        return {
            "execution_started": False,
            "revalidation_plan": [
                {"model_id": "model-B", "priority": 2,
                 "execution_authorized": False, "revalidation_required": True},
                {"model_id": "model-A", "priority": 0,
                 "execution_authorized": False, "revalidation_required": True},
            ],
        }

    def test_enqueue_orders_jobs_and_persists_journal(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="impact-001")
        self.assertEqual(result["status"], "queued")
        self.assertEqual([job["model_id"] for job in result["jobs"]], ["model-A", "model-B"])
        self.assertTrue(all(job["created"] for job in result["jobs"]))
        self.assertFalse(result["execution_started"])
        events = self.queue.list_events(job_id=result["jobs"][0]["job_id"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "enqueued")
        self.assertEqual(events[0]["new_status"], "queued")

    def test_signed_external_anchor_publish_and_verify(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="signed-anchor")
        job_id = result["jobs"][0]["job_id"]
        private_key = Ed25519PrivateKey.generate()
        public_bytes = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        store = {}
        def writer(record):
            store[record["anchor_key"]] = dict(record)
            return {"anchor_id": "signed-store:1", "record_sha256": record["record_sha256"]}
        published = self.queue.publish_signed_external_integrity_anchor(
            job_id=job_id, key_id="test-key-1",
            signing_key=private_key, anchor_writer=writer,
        )
        record = published["record"]
        self.assertEqual(record["signature_algorithm"], "Ed25519")
        verified = self.queue.verify_signed_external_integrity_anchor(
            job_id=job_id, event_sequence=record["event_sequence"],
            anchor_reader=store.get,
            public_key_resolver=lambda key_id: public_bytes if key_id == "test-key-1" else (_ for _ in ()).throw(KeyError(key_id)),
        )
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["key_id"], "test-key-1")

    def test_signed_external_anchor_rejects_wrong_key_and_signature_tampering(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="signed-anchor-tamper")
        job_id = result["jobs"][0]["job_id"]
        signer = Ed25519PrivateKey.generate()
        wrong = Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        store = {}
        published = self.queue.publish_signed_external_integrity_anchor(
            job_id=job_id, key_id="trusted-key", signing_key=signer,
            anchor_writer=lambda record: (
                store.update({record["anchor_key"]: dict(record)})
                or {"anchor_id": "signed-store:2", "record_sha256": record["record_sha256"]}
            ),
        )
        seq = published["record"]["event_sequence"]
        self.assertEqual(self.queue.verify_signed_external_integrity_anchor(
            job_id=job_id, event_sequence=seq, anchor_reader=store.get,
            public_key_resolver=lambda _: wrong,
        )["reason"], "signature_invalid")
        key = published["record"]["anchor_key"]
        store[key]["signature"] = base64.b64encode(b"\x00" * 64).decode("ascii")
        self.assertEqual(self.queue.verify_signed_external_integrity_anchor(
            job_id=job_id, event_sequence=seq, anchor_reader=store.get,
            public_key_resolver=lambda _: signer.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            ),
        )["reason"], "signature_invalid")

    def test_signed_external_anchor_rejects_invalid_signature_encoding(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="signed-anchor-bad-encoding")
        job_id = result["jobs"][0]["job_id"]
        signer = Ed25519PrivateKey.generate()
        store = {}
        published = self.queue.publish_signed_external_integrity_anchor(
            job_id=job_id, key_id="test-key",
            signing_key=signer,
            anchor_writer=lambda record: (
                store.update({record["anchor_key"]: dict(record)})
                or {"anchor_id": "signed-store:3", "record_sha256": record["record_sha256"]}
            ),
        )
        seq = published["record"]["event_sequence"]
        store[published["record"]["anchor_key"]]["signature"] = "not-base64!"
        self.assertEqual(self.queue.verify_signed_external_integrity_anchor(
            job_id=job_id, event_sequence=seq, anchor_reader=store.get,
            public_key_resolver=lambda _: b"\x00" * 32,
        )["reason"], "signature_encoding_invalid")

    def test_external_anchor_publish_and_verify_round_trip(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="external-anchor")
        job_id = result["jobs"][0]["job_id"]
        external_store = {}
        def writer(record):
            external_store[record["anchor_key"]] = dict(record)
            return {"anchor_id": "test-store:1", "record_sha256": record["record_sha256"]}
        published = self.queue.publish_external_integrity_anchor(
            job_id=job_id, anchor_writer=writer
        )
        record = published["record"]
        verified = self.queue.verify_external_integrity_anchor(
            job_id=job_id, event_sequence=record["event_sequence"],
            anchor_reader=external_store.get,
        )
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["record_sha256"], record["record_sha256"])

    def test_external_anchor_detects_missing_or_modified_remote_record(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="external-anchor-tamper")
        job_id = result["jobs"][0]["job_id"]
        store = {}
        published = self.queue.publish_external_integrity_anchor(
            job_id=job_id,
            anchor_writer=lambda record: (
                store.update({record["anchor_key"]: dict(record)})
                or {"anchor_id": "test-store:2", "record_sha256": record["record_sha256"]}
            ),
        )
        seq = published["record"]["event_sequence"]
        self.assertFalse(self.queue.verify_external_integrity_anchor(
            job_id=job_id, event_sequence=seq, anchor_reader=lambda key: None
        )["valid"])
        key = published["record"]["anchor_key"]
        store[key]["head_hash"] = "tampered"
        self.assertEqual(
            self.queue.verify_external_integrity_anchor(
                job_id=job_id, event_sequence=seq, anchor_reader=store.get
            )["reason"],
            "external_anchor_digest_invalid",
        )

    def test_external_anchor_rejects_invalid_writer_receipt(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="external-anchor-receipt")
        job_id = result["jobs"][0]["job_id"]
        with self.assertRaisesRegex(RuntimeError, "digest does not match"):
            self.queue.publish_external_integrity_anchor(
                job_id=job_id,
                anchor_writer=lambda record: {
                    "anchor_id": "test-store:bad", "record_sha256": "wrong"
                },
            )

    def test_integrity_checkpoint_verifies_and_remains_valid_after_append(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="checkpoint-basic")
        job_id = result["jobs"][0]["job_id"]
        first = self.queue.create_integrity_checkpoint(job_id=job_id)
        repeated = self.queue.create_integrity_checkpoint(job_id=job_id)
        self.assertEqual(first, repeated)
        self.assertEqual(first["event_sequence"], 1)
        verified = self.queue.verify_integrity_checkpoints(job_id=job_id)
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["verified_checkpoints"], 1)

        with self.queue._connect() as db:
            self.queue.append_event(
                db, job_id=job_id, event_type="test-transition",
                previous_status="queued", new_status="queued",
                principal_id="agent:planner", authorization_reason="test",
                created_at="2026-12-10T12:00:00+00:00",
            )
        later = self.queue.verify_integrity_checkpoints(job_id=job_id)
        self.assertTrue(later["valid"])
        self.assertEqual(later["checkpointed_sequence"], 1)
        self.assertEqual(later["chain"]["verified_events"], 2)

        second = self.queue.create_integrity_checkpoint(job_id=job_id)
        latest_sequence = self.queue.list_events(job_id=job_id)[-1]["sequence"]
        self.assertEqual(second["event_sequence"], latest_sequence)
        self.assertGreater(second["event_sequence"], first["event_sequence"])
        self.assertEqual(self.queue.verify_integrity_checkpoints(job_id=job_id)["verified_checkpoints"], 2)

    def test_integrity_checkpoint_rejects_tampered_checkpoint(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="checkpoint-tamper")
        job_id = result["jobs"][0]["job_id"]
        self.queue.create_integrity_checkpoint(job_id=job_id)
        with sqlite3.connect(self.queue.database) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "UPDATE scientific_revalidation_integrity_checkpoints "
                    "SET head_hash='tampered' WHERE job_id=?", (job_id,)
                )
        self.assertTrue(self.queue.verify_integrity_checkpoints(job_id=job_id)["valid"])

    def test_integrity_checkpoint_requires_valid_chain_and_nonempty_journal(self):
        with self.assertRaisesRegex(ValueError, "empty event journal"):
            self.queue.create_integrity_checkpoint(job_id="missing-job")
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="checkpoint-invalid")
        job_id = result["jobs"][0]["job_id"]
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='altered' WHERE job_id=?",
                (job_id,),
            )
        with self.assertRaisesRegex(RuntimeError, "invalid event journal"):
            self.queue.create_integrity_checkpoint(job_id=job_id)

    def test_event_hash_chain_detects_tampering(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="hash-chain")
        job_id = result["jobs"][0]["job_id"]
        verified = self.queue.verify_event_chain(job_id=job_id)
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["verified_events"], 1)
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='tampered' WHERE job_id=?",
                (job_id,),
            )
        corrupted = self.queue.verify_event_chain(job_id=job_id)
        self.assertFalse(corrupted["valid"])
        self.assertEqual(corrupted["failed_sequence"], 1)
    def test_corrupt_event_chain_blocks_future_append(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="append-after-tamper")
        job_id = result["jobs"][0]["job_id"]
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='tampered' WHERE job_id=?",
                (job_id,),
            )
        with self.assertRaisesRegex(RuntimeError, "event journal integrity"):
            with self.queue._connect() as db:
                self.queue.append_event(
                    db, job_id=job_id, event_type="claimed",
                    previous_status="queued", new_status="running",
                    principal_id="agent:planner",
                    authorization_reason="test", created_at="2026-12-10T00:00:00+00:00",
                )
    def test_idempotent_enqueue_does_not_duplicate_jobs(self):
        first = self.queue.enqueue_plan(self.plan(), idempotency_key="impact-002")
        second = self.queue.enqueue_plan(self.plan(), idempotency_key="impact-002")
        self.assertEqual(len(self.queue.list_jobs()), 2)
        self.assertTrue(all(job["created"] for job in first["jobs"]))
        self.assertTrue(all(not job["created"] for job in second["jobs"]))

    def test_idempotency_key_cannot_be_reused_for_different_plan(self):
        self.queue.enqueue_plan(self.plan(), idempotency_key="impact-003")
        changed = self.plan()
        changed["revalidation_plan"][0]["priority"] = 9
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(changed, idempotency_key="impact-003")

    def test_denied_enqueue_and_read_fail_closed(self):
        denied = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "denied.db",
            principal_id="agent:denied",
            authorizer=lambda **request: Decision(False),
        )
        with self.assertRaises(PermissionError):
            denied.enqueue_plan(self.plan(), idempotency_key="denied")
        with self.assertRaises(PermissionError):
            denied.list_jobs()

    def test_rejects_plan_claiming_execution_or_authority(self):
        plan = self.plan()
        plan["execution_started"] = True
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="unsafe")
        plan = self.plan()
        plan["revalidation_plan"][0]["execution_authorized"] = True
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="unsafe-2")

    def test_batch_enqueue_is_atomic_when_later_model_is_denied(self):
        denied_models = {"model-B"}

        def selective_authorizer(**request):
            return Decision(not any(
                request["resource"].endswith(f"/{model}/revalidation-queue")
                for model in denied_models
            ))

        queue = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "atomic.db",
            principal_id="agent:planner",
            authorizer=selective_authorizer,
        )
        with self.assertRaises(PermissionError):
            queue.enqueue_plan(self.plan(), idempotency_key="atomic-denied")
        self.assertEqual(queue.list_jobs(), [])

    def test_non_finite_plan_payload_is_rejected_before_authorization_or_writes(self):
        plan = self.plan()
        plan["revalidation_plan"][0]["metadata"] = {"confidence": float("nan")}
        before = len(self.decisions)
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="non-finite")
        self.assertEqual(len(self.decisions), before)
        self.assertEqual(self.queue.list_jobs(), [])
    def test_duplicate_model_in_batch_is_rejected_before_writes(self):
        plan = self.plan()
        plan["revalidation_plan"].append(dict(plan["revalidation_plan"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate model_id"):
            self.queue.enqueue_plan(plan, idempotency_key="duplicate-model")
        self.assertEqual(self.queue.list_jobs(), [])

    def test_rejects_invalid_priority_and_identifier(self):
        plan = self.plan()
        plan["revalidation_plan"][0]["priority"] = -1
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="bad-priority")
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(self.plan(), idempotency_key="")

    def test_schema_migration_rolls_back_when_version_update_fails(self):
        database = Path(self.temp.name) / "migration-rollback.db"
        # A legacy event table without lease_generation forces an ALTER during migration.
        with sqlite3.connect(database) as db:
            db.executescript("""
                CREATE TABLE scientific_revalidation_jobs (
                    job_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    model_id TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    plan_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE scientific_revalidation_job_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    previous_status TEXT,
                    new_status TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    authorization_reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    previous_event_hash TEXT,
                    event_hash TEXT
                );
                CREATE TABLE scientific_revalidation_schema_metadata (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    schema_version INTEGER NOT NULL CHECK (schema_version >= 0)
                );
                INSERT INTO scientific_revalidation_schema_metadata VALUES (1, 0);
                CREATE TRIGGER reject_schema_version_update
                BEFORE UPDATE OF schema_version ON scientific_revalidation_schema_metadata
                BEGIN SELECT RAISE(ABORT, 'injected migration failure'); END;
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected migration failure"):
            SQLiteScientificRevalidationQueue(
                database, principal_id="agent:migrator", authorizer=self.authorize
            )
        with sqlite3.connect(database) as db:
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(scientific_revalidation_job_events)"
            )}
            version = db.execute(
                "SELECT schema_version FROM scientific_revalidation_schema_metadata"
            ).fetchone()[0]
        self.assertNotIn("lease_generation", columns)
        self.assertEqual(version, 0)

    def test_concurrent_schema_initialization_is_serialized(self):
        database = Path(self.temp.name) / "concurrent-init.db"
        barrier = threading.Barrier(6)
        successes = []
        failures = []

        def initialize(index):
            try:
                barrier.wait(timeout=5)
                queue = SQLiteScientificRevalidationQueue(
                    database, principal_id=f"agent:init-{index}",
                    authorizer=self.authorize
                )
                successes.append(queue)
            except Exception as exc:  # surfaced below with the original exception
                failures.append(exc)

        threads = [threading.Thread(target=initialize, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(failures, [])
        self.assertEqual(len(successes), 6)
        with sqlite3.connect(database) as db:
            version = db.execute(
                "SELECT schema_version FROM scientific_revalidation_schema_metadata "
                "WHERE singleton_id=1"
            ).fetchone()[0]
        self.assertEqual(version, SQLiteScientificRevalidationQueue.SCHEMA_VERSION)

    def test_future_schema_version_is_rejected_without_downgrade(self):
        database = Path(self.temp.name) / "future-schema.db"
        with sqlite3.connect(database) as db:
            db.execute("""
                CREATE TABLE scientific_revalidation_schema_metadata (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    schema_version INTEGER NOT NULL CHECK (schema_version >= 0)
                )
            """)
            db.execute(
                "INSERT INTO scientific_revalidation_schema_metadata VALUES (1, ?)",
                (SQLiteScientificRevalidationQueue.SCHEMA_VERSION + 1,),
            )
        with self.assertRaisesRegex(RuntimeError, "newer than supported"):
            SQLiteScientificRevalidationQueue(
                database, principal_id="agent:migrator", authorizer=self.authorize
            )
        with sqlite3.connect(database) as db:
            version = db.execute(
                "SELECT schema_version FROM scientific_revalidation_schema_metadata"
            ).fetchone()[0]
        self.assertEqual(version, SQLiteScientificRevalidationQueue.SCHEMA_VERSION + 1)

    def test_legacy_hash_chain_survives_lease_generation_migration(self):
        database = Path(self.temp.name) / "legacy.db"
        job_id = "legacy-job-001"
        created_at = "2025-01-02T03:04:05+00:00"
        with sqlite3.connect(database) as db:
            db.executescript("""
                CREATE TABLE scientific_revalidation_jobs (
                    job_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    model_id TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    plan_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE scientific_revalidation_job_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    previous_status TEXT,
                    new_status TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    authorization_reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    previous_event_hash TEXT,
                    event_hash TEXT,
                    FOREIGN KEY(job_id) REFERENCES scientific_revalidation_jobs(job_id)
                );
            """)
            db.execute(
                """INSERT INTO scientific_revalidation_jobs
                VALUES (?,?,?,?,?,?,?,?)""",
                (job_id, "legacy-key", "legacy-model", 0, "{}", "legacy-plan-hash",
                 "queued", created_at),
            )
            legacy_event = {
                "sequence": 1, "job_id": job_id, "event_type": "enqueued",
                "previous_status": None, "new_status": "queued",
                "principal_id": "agent:legacy",
                "authorization_reason": "sael_authorized",
                "created_at": created_at, "previous_event_hash": None,
            }
            legacy_hash = hashlib.sha256(json.dumps(
                legacy_event, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")).hexdigest()
            db.execute(
                """INSERT INTO scientific_revalidation_job_events
                (job_id,event_type,previous_status,new_status,principal_id,
                 authorization_reason,created_at,previous_event_hash,event_hash)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (job_id, "enqueued", None, "queued", "agent:legacy",
                 "sael_authorized", created_at, None, legacy_hash),
            )

        migrated = SQLiteScientificRevalidationQueue(
            database, principal_id="agent:migrator", authorizer=self.authorize
        )
        self.assertTrue(migrated.verify_event_chain(job_id=job_id)["valid"])
        with sqlite3.connect(database) as db:
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(scientific_revalidation_job_events)"
            )}
            self.assertIn("lease_generation", columns)
            schema_version = db.execute(
                "SELECT schema_version FROM scientific_revalidation_schema_metadata "
                "WHERE singleton_id=1"
            ).fetchone()[0]
            self.assertEqual(schema_version, SQLiteScientificRevalidationQueue.SCHEMA_VERSION)
            row = db.execute(
                "SELECT lease_generation,event_hash FROM scientific_revalidation_job_events"
            ).fetchone()
            self.assertEqual(row[0], 0)
            self.assertEqual(row[1], legacy_hash)

        # Reopening must be idempotent: no rows are added and old hashes stay byte-for-byte.
        SQLiteScientificRevalidationQueue(
            database, principal_id="agent:migrator", authorizer=self.authorize
        )
        with sqlite3.connect(database) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM scientific_revalidation_job_events"
            ).fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT event_hash FROM scientific_revalidation_job_events"
            ).fetchone()[0], legacy_hash)




if __name__ == "__main__":
    unittest.main()
