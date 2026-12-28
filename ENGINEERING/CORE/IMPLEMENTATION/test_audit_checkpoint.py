"""Tests for independently stored delegation audit checkpoints."""
import unittest

from ENGINEERING.CORE.IMPLEMENTATION.audit_checkpoint import (
    AuditAnchorConflictError,
    AuditAnchorError,
    AuditAnchorRollbackError,
    DelegationAuditAnchor,
)

class FakeRegistry:
    def __init__(self, events=(), head="0" * 64):
        self.events = list(events)
        self.head = head
        self.fail_integrity = False
    def audit_events(self):
        if self.fail_integrity:
            raise ValueError("audit chain verification failed")
        return list(self.events)
    def audit_head(self):
        if self.fail_integrity:
            raise ValueError("audit chain verification failed")
        return self.head

class FakeExternalStore:
    def __init__(self):
        self.checkpoint = None
        self.fail_compare_and_set = False
        self.write_count = 0
    def read_checkpoint(self):
        return dict(self.checkpoint) if self.checkpoint is not None else None
    def compare_and_set(self, *, expected_head_digest, checkpoint):
        current = self.checkpoint.get("head_digest") if self.checkpoint else None
        if self.fail_compare_and_set or current != expected_head_digest:
            return False
        self.checkpoint = dict(checkpoint)
        self.write_count += 1
        return True

class DelegationAuditAnchorTests(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry([{"event_id": 1}, {"event_id": 2}], "a" * 64)
        self.store = FakeExternalStore()
        self.anchor = DelegationAuditAnchor(registry=self.registry, store=self.store)

    def test_first_checkpoint_is_published(self):
        result = self.anchor.publish()
        self.assertEqual(result["status"], "PUBLISHED")
        self.assertEqual(result["event_count"], 2)
        self.assertEqual(self.store.checkpoint["head_digest"], "a" * 64)

    def test_same_checkpoint_is_idempotent(self):
        self.anchor.publish()
        result = self.anchor.publish()
        self.assertEqual(result["status"], "ALREADY_CURRENT")
        self.assertEqual(self.store.write_count, 1)

    def test_newer_checkpoint_advances_anchor(self):
        self.anchor.publish()
        self.registry.events.append({"event_id": 3})
        self.registry.head = "b" * 64
        result = self.anchor.publish()
        self.assertEqual(result["status"], "PUBLISHED")
        self.assertEqual(result["event_count"], 3)

    def test_older_local_journal_is_detected_as_rollback(self):
        self.anchor.publish()
        self.registry.events = [{"event_id": 1}]
        self.registry.head = "c" * 64
        with self.assertRaises(AuditAnchorRollbackError):
            self.anchor.publish()

    def test_same_count_with_different_digest_is_detected(self):
        self.anchor.publish()
        self.registry.head = "d" * 64
        with self.assertRaises(AuditAnchorRollbackError):
            self.anchor.publish()

    def test_compare_and_set_race_fails_closed(self):
        self.store.fail_compare_and_set = True
        with self.assertRaises(AuditAnchorConflictError):
            self.anchor.publish()

    def test_empty_journal_can_be_anchored(self):
        result = DelegationAuditAnchor(registry=FakeRegistry(), store=self.store).publish()
        self.assertEqual(result["event_count"], 0)
        self.assertEqual(result["last_event_id"], 0)

    def test_invalid_external_checkpoint_is_rejected(self):
        self.store.checkpoint = {"format_version": 1, "event_count": 5, "last_event_id": 5, "head_digest": "z" * 64}
        with self.assertRaises(AuditAnchorError):
            self.anchor.publish()

    def test_registry_integrity_failure_prevents_external_write(self):
        self.registry.fail_integrity = True
        with self.assertRaises(ValueError):
            self.anchor.publish()
        self.assertEqual(self.store.write_count, 0)

if __name__ == "__main__":
    unittest.main()
