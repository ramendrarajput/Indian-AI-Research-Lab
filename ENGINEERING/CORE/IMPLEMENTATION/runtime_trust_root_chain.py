"""Cross-signed, append-only trust-root transition chain for BRAHMA Runtime."""
from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
import json
import sqlite3
from pathlib import Path
from cryptography.hazmat.primitives import serialization

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def _raw_key(value: bytes) -> Ed25519PublicKey:
    if not isinstance(value, bytes) or len(value) != 32:
        raise ValueError("Trust roots must be raw Ed25519 public keys.")
    return Ed25519PublicKey.from_public_bytes(value)


@dataclass(frozen=True, slots=True)
class TrustRootTransition:
    sequence: int
    previous_root_sha256: str
    new_root_public_key: bytes
    effective_at: int
    recorded_at: int

    def canonical_bytes(self) -> bytes:
        if (isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1
                or not isinstance(self.previous_root_sha256, str)
                or len(self.previous_root_sha256) != 64
                or isinstance(self.effective_at, bool) or not isinstance(self.effective_at, int)
                or isinstance(self.recorded_at, bool) or not isinstance(self.recorded_at, int)):
            raise ValueError("Trust-root transition fields are invalid.")
        _raw_key(self.new_root_public_key)
        try:
            int(self.previous_root_sha256, 16)
        except ValueError as error:
            raise ValueError("Previous root digest must be hexadecimal SHA-256.") from error
        return json.dumps({
            "schema_version": 1, "sequence": self.sequence,
            "previous_root_sha256": self.previous_root_sha256,
            "new_root_public_key": base64.b64encode(self.new_root_public_key).decode("ascii"),
            "effective_at": self.effective_at, "recorded_at": self.recorded_at,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")


class TrustRootTransitionChain:
    """Pinned-genesis trust chain; transitions require old-root authorization and new-root possession."""

    def __init__(self, *, database: str | Path, bootstrap_root_public_key: bytes):
        _raw_key(bootstrap_root_public_key)
        self._database = str(database)
        self._bootstrap = bootstrap_root_public_key
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._database) as connection:
            existing = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trust_root_transitions'"
            ).fetchone() is not None
            connection.execute("""
                CREATE TABLE IF NOT EXISTS trust_root_transitions (
                    sequence INTEGER PRIMARY KEY,
                    previous_root_sha256 TEXT NOT NULL,
                    new_root_public_key BLOB NOT NULL,
                    effective_at INTEGER NOT NULL,
                    recorded_at INTEGER NOT NULL,
                    payload BLOB NOT NULL,
                    old_root_signature BLOB NOT NULL,
                    new_root_signature BLOB NOT NULL,
                    transition_sha256 TEXT NOT NULL UNIQUE
                )
            """)
            if not existing:
                for action in ("UPDATE", "DELETE"):
                    connection.execute(f"""
                        CREATE TRIGGER trust_root_transitions_no_{action.lower()}
                        BEFORE {action} ON trust_root_transitions BEGIN
                            SELECT RAISE(ABORT, 'trust-root transition history is immutable');
                        END
                    """)

    @property
    def bootstrap_root_public_key(self) -> bytes:
        return self._bootstrap

    @staticmethod
    def root_digest(public_key: bytes) -> str:
        _raw_key(public_key)
        return hashlib.sha256(public_key).hexdigest()

    @staticmethod
    def _transition_digest(payload: bytes, old_signature: bytes, new_signature: bytes) -> str:
        return hashlib.sha256(
            payload + b"\x00" + old_signature + b"\x00" + new_signature
        ).hexdigest()

    def current_root(self) -> bytes:
        self.verify_integrity()
        with sqlite3.connect(self._database) as connection:
            row = connection.execute(
                "SELECT new_root_public_key FROM trust_root_transitions ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        return self._bootstrap if row is None else bytes(row[0])

    def root_for_timestamp(self, timestamp: int) -> bytes:
        """Resolve the root authorized at a signed record's trusted timestamp."""
        if isinstance(timestamp, bool) or not isinstance(timestamp, int):
            raise ValueError("Trust-root lookup timestamp must be an integer.")
        self.verify_integrity()
        with sqlite3.connect(self._database) as connection:
            row = connection.execute(
                "SELECT new_root_public_key FROM trust_root_transitions "
                "WHERE effective_at <= ? ORDER BY sequence DESC LIMIT 1",
                (timestamp,),
            ).fetchone()
        return self._bootstrap if row is None else bytes(row[0])

    def verify_signature(self, *, payload: bytes, signature: bytes, signed_at: int) -> None:
        """Verify a root-authorized record against the root active at signed_at."""
        try:
            _raw_key(self.root_for_timestamp(signed_at)).verify(signature, payload)
        except InvalidSignature as error:
            raise ValueError("Trust-root chain signature verification failed.") from error

    def append_transition(self, *, transition: TrustRootTransition,
                          old_root_signature: bytes, new_root_signature: bytes) -> str:
        payload = transition.canonical_bytes()
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            self._verify_connection(connection)
            previous = connection.execute(
                "SELECT sequence, new_root_public_key, effective_at, recorded_at "
                "FROM trust_root_transitions ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            current_root = self._bootstrap if previous is None else bytes(previous[1])
            expected_sequence = 1 if previous is None else previous[0] + 1
            previous_effective = -1 if previous is None else previous[2]
            previous_recorded = -1 if previous is None else previous[3]
            if transition.sequence != expected_sequence:
                raise ValueError("Trust-root transition sequence must be contiguous.")
            if transition.previous_root_sha256 != self.root_digest(current_root):
                raise ValueError("Trust-root transition does not extend the current root.")
            if transition.effective_at <= previous_effective or transition.recorded_at < previous_recorded:
                raise ValueError("Trust-root transition times must be monotonic.")
            try:
                _raw_key(current_root).verify(old_root_signature, payload)
                _raw_key(transition.new_root_public_key).verify(new_root_signature, payload)
            except (InvalidSignature, TypeError, ValueError) as error:
                raise ValueError("Trust-root transition cross-signature is invalid.") from error
            digest = self._transition_digest(payload, old_root_signature, new_root_signature)
            connection.execute(
                "INSERT INTO trust_root_transitions "
                "(sequence,previous_root_sha256,new_root_public_key,effective_at,recorded_at,"
                "payload,old_root_signature,new_root_signature,transition_sha256) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (transition.sequence, transition.previous_root_sha256,
                 transition.new_root_public_key, transition.effective_at,
                 transition.recorded_at, payload, old_root_signature,
                 new_root_signature, digest),
            )
        return digest

    def export_recovery_bundle(self, *, signing_key: Ed25519PrivateKey,
                               generated_at: int) -> dict:
        """Create a portable, root-signed recovery bundle for independent storage."""
        if isinstance(generated_at, bool) or not isinstance(generated_at, int):
            raise ValueError("Recovery bundle timestamp must be an integer.")
        self.verify_integrity()
        current = self.current_root()
        signer_public = signing_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        if signer_public != current:
            raise ValueError("Recovery bundle signer is not the current trust root.")
        with sqlite3.connect(self._database) as connection:
            rows = connection.execute(
                "SELECT sequence,previous_root_sha256,new_root_public_key,effective_at,recorded_at,"
                "payload,old_root_signature,new_root_signature,transition_sha256 "
                "FROM trust_root_transitions ORDER BY sequence"
            ).fetchall()
        transitions = [{
            "sequence": row[0], "previous_root_sha256": row[1],
            "new_root_public_key": base64.b64encode(bytes(row[2])).decode("ascii"),
            "effective_at": row[3], "recorded_at": row[4],
            "payload": base64.b64encode(bytes(row[5])).decode("ascii"),
            "old_root_signature": base64.b64encode(bytes(row[6])).decode("ascii"),
            "new_root_signature": base64.b64encode(bytes(row[7])).decode("ascii"),
            "transition_sha256": row[8],
        } for row in rows]
        sequence = len(rows)
        last_recorded = 0 if not rows else rows[-1][4]
        if generated_at < last_recorded:
            raise ValueError("Recovery bundle timestamp predates the latest transition.")
        transitions_digest = hashlib.sha256(
            b"".join(bytes.fromhex(row["transition_sha256"]) for row in transitions)
        ).hexdigest()
        checkpoint = {
            "schema_version": 1, "bootstrap_root_sha256": self.root_digest(self._bootstrap),
            "sequence": sequence, "current_root_sha256": self.root_digest(current),
            "transitions_digest": transitions_digest, "generated_at": generated_at,
        }
        checkpoint_bytes = json.dumps(
            checkpoint, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        return {
            "schema_version": 1,
            "bootstrap_root_public_key": base64.b64encode(self._bootstrap).decode("ascii"),
            "transitions": transitions,
            "checkpoint": checkpoint,
            "checkpoint_signature": base64.b64encode(signing_key.sign(checkpoint_bytes)).decode("ascii"),
        }

    @staticmethod
    def verify_recovery_bundle(bundle: dict, *, pinned_bootstrap_root: bytes,
                               expected_min_sequence: int = 0) -> dict:
        """Verify portable history; expected_min_sequence must come from independent durable storage."""
        _raw_key(pinned_bootstrap_root)
        if (isinstance(expected_min_sequence, bool) or not isinstance(expected_min_sequence, int)
                or expected_min_sequence < 0):
            raise ValueError("Expected minimum trust-root sequence is invalid.")
        if not isinstance(bundle, dict) or bundle.get("schema_version") != 1:
            raise ValueError("Recovery bundle schema is unsupported.")
        try:
            supplied_bootstrap = base64.b64decode(bundle["bootstrap_root_public_key"], validate=True)
            transitions = bundle["transitions"]
            checkpoint = bundle["checkpoint"]
            signature = base64.b64decode(bundle["checkpoint_signature"], validate=True)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Recovery bundle encoding is invalid.") from error
        if supplied_bootstrap != pinned_bootstrap_root:
            raise ValueError("Recovery bundle bootstrap root does not match pinned root.")
        if not isinstance(transitions, list) or not isinstance(checkpoint, dict):
            raise ValueError("Recovery bundle structure is invalid.")
        current = pinned_bootstrap_root
        last_effective = last_recorded = -1
        transition_digests = []
        for expected, item in enumerate(transitions, 1):
            try:
                transition = TrustRootTransition(
                    sequence=item["sequence"],
                    previous_root_sha256=item["previous_root_sha256"],
                    new_root_public_key=base64.b64decode(item["new_root_public_key"], validate=True),
                    effective_at=item["effective_at"], recorded_at=item["recorded_at"],
                )
                payload = base64.b64decode(item["payload"], validate=True)
                old_sig = base64.b64decode(item["old_root_signature"], validate=True)
                new_sig = base64.b64decode(item["new_root_signature"], validate=True)
                digest = item["transition_sha256"]
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError("Recovery bundle transition encoding is invalid.") from error
            canonical = transition.canonical_bytes()
            if transition.sequence != expected or transition.previous_root_sha256 != TrustRootTransitionChain.root_digest(current):
                raise ValueError("Recovery bundle transition sequence or predecessor is invalid.")
            if transition.effective_at <= last_effective or transition.recorded_at < last_recorded:
                raise ValueError("Recovery bundle transition timestamps are not monotonic.")
            if payload != canonical:
                raise ValueError("Recovery bundle transition payload is not canonical.")
            try:
                _raw_key(current).verify(old_sig, payload)
                _raw_key(transition.new_root_public_key).verify(new_sig, payload)
            except (InvalidSignature, TypeError, ValueError) as error:
                raise ValueError("Recovery bundle transition cross-signature is invalid.") from error
            calculated = TrustRootTransitionChain._transition_digest(payload, old_sig, new_sig)
            if digest != calculated:
                raise ValueError("Recovery bundle transition digest is invalid.")
            transition_digests.append(bytes.fromhex(calculated))
            current = transition.new_root_public_key
            last_effective, last_recorded = transition.effective_at, transition.recorded_at
        try:
            expected_sequence = checkpoint["sequence"]
            generated_at = checkpoint["generated_at"]
            if (checkpoint["schema_version"] != 1 or expected_sequence != len(transitions)
                    or isinstance(generated_at, bool) or not isinstance(generated_at, int)
                    or generated_at < last_recorded
                    or checkpoint["bootstrap_root_sha256"] != TrustRootTransitionChain.root_digest(pinned_bootstrap_root)
                    or checkpoint["current_root_sha256"] != TrustRootTransitionChain.root_digest(current)
                    or checkpoint["transitions_digest"] != hashlib.sha256(b"".join(transition_digests)).hexdigest()):
                raise ValueError
            checkpoint_bytes = json.dumps(
                checkpoint, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
            _raw_key(current).verify(signature, checkpoint_bytes)
        except (KeyError, TypeError, InvalidSignature, ValueError) as error:
            raise ValueError("Recovery bundle checkpoint signature or metadata is invalid.") from error
        if expected_sequence < expected_min_sequence:
            raise ValueError("Recovery bundle is older than the independently pinned minimum sequence.")
        return {
            "valid": True, "sequence": expected_sequence,
            "current_root_public_key": current, "generated_at": generated_at,
        }


    @staticmethod
    def verify_witnessed_recovery_bundle(
        bundle: dict, *, pinned_bootstrap_root: bytes,
        witness_public_key: bytes, witness_record: dict,
        expected_nonce: str, expected_min_sequence: int = 0,
    ) -> dict:
        """Verify a recovery bundle plus an independently signed anti-rollback witness.

        The witness key must be provisioned outside the registry being recovered.
        The witness record binds the exact canonical bundle digest and sequence.
        """
        _raw_key(witness_public_key)
        if (not isinstance(expected_nonce, str) or not expected_nonce
                or len(expected_nonce) > 256):
            raise ValueError("Expected independent witness challenge is invalid.")
        verified = TrustRootTransitionChain.verify_recovery_bundle(
            bundle, pinned_bootstrap_root=pinned_bootstrap_root,
            expected_min_sequence=expected_min_sequence,
        )
        if not isinstance(witness_record, dict):
            raise ValueError("Independent witness record is invalid.")
        try:
            sequence = witness_record["sequence"]
            witnessed_at = witness_record["witnessed_at"]
            bundle_sha256 = witness_record["bundle_sha256"]
            nonce = witness_record["nonce"]
            signature = base64.b64decode(witness_record["signature"], validate=True)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Independent witness record encoding is invalid.") from error
        if (isinstance(sequence, bool) or not isinstance(sequence, int)
                or isinstance(witnessed_at, bool) or not isinstance(witnessed_at, int)
                or sequence != verified["sequence"]
                or sequence < expected_min_sequence
                or witnessed_at < verified["generated_at"]):
            raise ValueError("Independent witness sequence or timestamp is invalid.")
        canonical_bundle = json.dumps(
            bundle, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        calculated_digest = hashlib.sha256(canonical_bundle).hexdigest()
        if bundle_sha256 != calculated_digest:
            raise ValueError("Independent witness does not bind this recovery bundle.")
        if nonce != expected_nonce:
            raise ValueError("Independent witness challenge does not match.")
        witness_payload = json.dumps({
            "schema_version": 1, "bundle_sha256": calculated_digest,
            "sequence": sequence, "witnessed_at": witnessed_at, "nonce": nonce,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            _raw_key(witness_public_key).verify(signature, witness_payload)
        except (InvalidSignature, TypeError, ValueError) as error:
            raise ValueError("Independent recovery witness signature is invalid.") from error
        return {**verified, "witnessed": True, "witnessed_at": witnessed_at,
                "bundle_sha256": calculated_digest}

    def verify_integrity(self) -> None:
        with sqlite3.connect(self._database) as connection:
            self._verify_connection(connection)

    def _verify_connection(self, connection) -> None:
        check = connection.execute("PRAGMA quick_check").fetchall()
        triggers = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        )}
        if check != [("ok",)]:
            raise RuntimeError("Trust-root transition database integrity check failed.")
        required = {"trust_root_transitions_no_update", "trust_root_transitions_no_delete"}
        if not required <= triggers:
            raise RuntimeError("Trust-root transition immutability triggers are missing.")
        rows = connection.execute(
            "SELECT sequence,previous_root_sha256,new_root_public_key,effective_at,recorded_at,"
            "payload,old_root_signature,new_root_signature,transition_sha256 "
            "FROM trust_root_transitions ORDER BY sequence"
        ).fetchall()
        current = self._bootstrap
        last_effective = last_recorded = -1
        for expected, row in enumerate(rows, 1):
            sequence, previous_digest, new_root, effective, recorded, payload, old_sig, new_sig, digest = row
            transition = TrustRootTransition(
                sequence, previous_digest, bytes(new_root), effective, recorded,
            )
            canonical = transition.canonical_bytes()
            if sequence != expected or previous_digest != self.root_digest(current):
                raise RuntimeError("Trust-root transition chain sequence or predecessor is invalid.")
            if effective <= last_effective or recorded < last_recorded:
                raise RuntimeError("Trust-root transition timestamps are not monotonic.")
            if canonical != payload:
                raise RuntimeError("Trust-root transition row differs from its signed payload.")
            try:
                _raw_key(current).verify(bytes(old_sig), bytes(payload))
                _raw_key(bytes(new_root)).verify(bytes(new_sig), bytes(payload))
            except (InvalidSignature, TypeError, ValueError) as error:
                raise RuntimeError("Trust-root transition signature verification failed.") from error
            if digest != self._transition_digest(bytes(payload), bytes(old_sig), bytes(new_sig)):
                raise RuntimeError("Trust-root transition digest is invalid.")
            current = bytes(new_root)
            last_effective, last_recorded = effective, recorded
