"""Adversarial tests for the strict Agent delegation grant contract."""
import unittest

from ENGINEERING.CORE.IMPLEMENTATION.agent_delegation_grant import (
    AgentDelegationGrant, DelegationGrantError, validate_child_grant,
)


def grant(**overrides):
    fields = dict(
        grant_id="grant:root", parent_grant_id=None,
        principal_id="principal:trusted", parent_agent_id=None,
        child_agent_id="agent:parent", task_id="task:alpha",
        actions=("memory.read", "research.search"),
        resources=("memory:public", "web:public"),
        issued_at=100, expires_at=200, depth=0, can_delegate=True,
    )
    fields.update(overrides)
    return AgentDelegationGrant(**fields)


def child(parent, **overrides):
    fields = dict(
        grant_id="grant:child", parent_grant_id=parent.grant_id,
        principal_id=parent.principal_id, parent_agent_id=parent.child_agent_id,
        child_agent_id="agent:child", task_id=parent.task_id,
        actions=("memory.read",), resources=("memory:public",),
        issued_at=110, expires_at=180, depth=parent.depth + 1,
        can_delegate=False,
    )
    fields.update(overrides)
    return AgentDelegationGrant(**fields)


class AgentDelegationGrantTests(unittest.TestCase):
    def test_valid_child_is_strictly_attenuated(self):
        parent = grant()
        delegated = child(parent)
        validate_child_grant(parent, delegated, max_depth=3)
        self.assertEqual(delegated.actions, ("memory.read",))
        self.assertEqual(delegated.resources, ("memory:public",))

    def test_wrong_parent_identity_or_grant_is_rejected(self):
        parent = grant()
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, parent_agent_id="agent:impostor"), max_depth=3)
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, parent_grant_id="grant:other"), max_depth=3)

    def test_permission_widening_is_rejected(self):
        parent = grant()
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, actions=("system.shell.execute",)), max_depth=3)
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, resources=("memory:secret",)), max_depth=3)

    def test_principal_and_task_substitution_are_rejected(self):
        parent = grant()
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, principal_id="principal:other"), max_depth=3)
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, task_id="task:other"), max_depth=3)

    def test_depth_and_parent_delegation_permission_are_enforced(self):
        parent = grant()
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent), max_depth=0)
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(grant(can_delegate=False), child(grant(can_delegate=False)), max_depth=3)

    def test_child_cannot_outlive_parent_or_predate_parent(self):
        parent = grant()
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, expires_at=201), max_depth=3)
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, issued_at=99), max_depth=3)

    def test_wildcards_and_duplicate_scopes_are_rejected(self):
        with self.assertRaises(DelegationGrantError):
            grant(actions=("*",))
        with self.assertRaises(DelegationGrantError):
            grant(resources=("memory:public", "memory:public"))

    def test_child_requires_parent_lineage_and_root_cannot_claim_parent(self):
        with self.assertRaises(DelegationGrantError):
            AgentDelegationGrant(
                grant_id="grant:child", parent_grant_id=None,
                principal_id="principal:trusted", parent_agent_id=None,
                child_agent_id="agent:child", task_id="task:alpha",
                actions=("memory.read",), resources=("memory:public",),
                issued_at=110, expires_at=180, depth=1, can_delegate=False,
            )
        with self.assertRaises(DelegationGrantError):
            grant(parent_grant_id="grant:fake", parent_agent_id="agent:fake")

    def test_noncanonical_identifiers_and_invalid_times_are_rejected(self):
        with self.assertRaises(DelegationGrantError):
            grant(child_agent_id=" agent:parent")
        with self.assertRaises(DelegationGrantError):
            grant(expires_at=100)
        with self.assertRaises(DelegationGrantError):
            grant(depth=True)


    def test_child_identity_and_grant_id_must_be_unique(self):
        parent = grant()
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, child_agent_id=parent.child_agent_id), max_depth=3)
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, grant_id=parent.grant_id), max_depth=3)

    def test_grant_at_maximum_depth_cannot_delegate_further(self):
        parent = grant(depth=1, grant_id="grant:parent", parent_grant_id="grant:root",
                       parent_agent_id="agent:root")
        with self.assertRaises(DelegationGrantError):
            validate_child_grant(parent, child(parent, depth=2, can_delegate=True), max_depth=2)

    def test_grant_is_immutable_and_serializes_canonically(self):
        parent = grant()
        with self.assertRaises((AttributeError, TypeError)):
            parent.depth = 2
        self.assertEqual(parent.to_dict()["actions"], ["memory.read", "research.search"])
        self.assertEqual(parent.to_dict()["v"], 1)


if __name__ == "__main__":
    unittest.main()
