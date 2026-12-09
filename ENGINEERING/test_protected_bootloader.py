"""Tests for the trusted deployment bootstrap seam in the application bootloader."""

import unittest
from unittest.mock import Mock, patch

from ENGINEERING import main as bootloader


class ProtectedBootloaderTests(unittest.TestCase):
    def test_provider_is_required(self):
        with self.assertRaisesRegex(TypeError, "trusted protected Runtime bootstrap_provider"):
            bootloader.initialize_protected_runtime(bootstrap_provider=None)

    def test_provider_must_return_mapping(self):
        with self.assertRaisesRegex(TypeError, "must return a dictionary"):
            bootloader.initialize_protected_runtime(bootstrap_provider=lambda: [])

    def test_incomplete_provider_contract_is_rejected_before_runtime_creation(self):
        with patch.object(bootloader.Runtime, "from_protected_bootstrap") as factory:
            with self.assertRaisesRegex(ValueError, "bootstrap is incomplete"):
                bootloader.initialize_protected_runtime(
                    bootstrap_provider=lambda: {"session_registry": object()}
                )
        factory.assert_not_called()

    def test_complete_provider_contract_boots_protected_public_facade(self):
        keys = {
            "session_registry",
            "session_lease",
            "session_signature",
            "authenticated_principal",
            "capability_authority",
            "execution_resource",
            "security_manager",
        }
        supplied = {key: object() for key in keys}
        context = object()
        runtime = Mock()
        runtime.boot.return_value = context

        with patch.object(
            bootloader.Runtime, "from_protected_bootstrap", return_value=runtime
        ) as factory:
            result = bootloader.initialize_protected_runtime(
                bootstrap_provider=lambda: supplied
            )

        factory.assert_called_once_with(**supplied)
        runtime.boot.assert_called_once_with()
        self.assertIs(result["runtime"], runtime)
        self.assertIs(result["runtime_context"], context)
        self.assertTrue(result["protected"])

    def test_boot_failure_attempts_cleanup_and_preserves_original_error(self):
        runtime = Mock()
        runtime.boot.side_effect = RuntimeError("signed lease rejected")

        with patch.object(
            bootloader.Runtime, "from_protected_bootstrap", return_value=runtime
        ):
            with self.assertRaisesRegex(RuntimeError, "signed lease rejected"):
                bootloader.initialize_protected_runtime(
                    bootstrap_provider=lambda: {
                        key: object()
                        for key in {
                            "session_registry",
                            "session_lease",
                            "session_signature",
                            "authenticated_principal",
                            "capability_authority",
                            "execution_resource",
                            "security_manager",
                        }
                    }
                )

        runtime.shutdown.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
