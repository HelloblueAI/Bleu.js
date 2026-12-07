"""
Tests for Bleu.js security module (QuantumSecurityManager, sync wrappers).
"""

from __future__ import annotations

import pytest

try:
    from bleujs.security import (
        CryptographyRequiredError,
        QuantumSecurityManager,
        SecurityError,
    )

    SECURITY_AVAILABLE = True
except ImportError:
    SECURITY_AVAILABLE = False


@pytest.fixture
def manager():
    """QuantumSecurityManager with Fernet (deterministic test key)."""
    if not SECURITY_AVAILABLE:
        pytest.skip("bleujs.security not available")
    pytest.importorskip("cryptography")
    return QuantumSecurityManager(
        encryption_level="standard",
        quantum_resistant=False,
        encryption_key="test-encryption-key-32-chars-min!!",
    )


class TestEncryptDecryptRoundTrip:
    def test_encrypt_decrypt_round_trip(self, manager):
        original = {"foo": "bar", "n": 1}
        encrypted = manager.encrypt_sync(original)
        assert encrypted["encrypted"] is True
        assert encrypted["algorithm"] == "Fernet"
        decrypted = manager.decrypt_sync(encrypted)
        assert decrypted == original

    def test_military_level_uses_fernet(self, manager):
        military = QuantumSecurityManager(
            encryption_level="military",
            encryption_key="test-encryption-key-32-chars-min!!",
        )
        payload = military.encrypt_sync("secret")
        assert payload["algorithm"] == "Fernet"
        assert military.decrypt_sync(payload) == "secret"

    def test_different_keys_fail_decrypt(self, manager):
        enc = manager.encrypt_sync("data")
        other = QuantumSecurityManager(encryption_key="other-key-other-key-other-key!!")
        with pytest.raises(SecurityError):
            other.decrypt_sync(enc)


class TestTampering:
    def test_modified_ciphertext_fails_decrypt(self, manager):
        enc = manager.encrypt_sync("tamper-test")
        token = enc["data"]
        tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
        enc["data"] = tampered
        with pytest.raises(SecurityError):
            manager.decrypt_sync(enc)

    def test_verify_integrity_fails_on_tampered_ciphertext(self, manager):
        original = {"x": 1}
        enc = manager.encrypt_sync(original)
        hashes = manager.generate_hashes_sync(original)
        enc["data"] = enc["data"][:-2] + "XX"
        result = manager.verify_integrity_sync(original, enc, hashes)
        assert result["valid"] is False
        assert result["ciphertext_match"] is False

    def test_verify_integrity_fails_on_wrong_hashes(self, manager):
        original = "data"
        enc = manager.encrypt_sync(original)
        bad_hashes = manager.generate_hashes_sync("other")
        result = manager.verify_integrity_sync(original, enc, bad_hashes)
        assert result["valid"] is False
        assert result["hash_match"] is False


class TestCryptographyRequired:
    def test_encrypt_without_cryptography_raises(self, monkeypatch):
        if not SECURITY_AVAILABLE:
            pytest.skip("bleujs.security not available")
        mgr = QuantumSecurityManager(encryption_key="test-key")
        monkeypatch.setattr(mgr, "cryptography_available", False)
        monkeypatch.setattr(mgr, "_fernet_key", None)
        with pytest.raises(CryptographyRequiredError):
            mgr.encrypt_sync("x")


class TestGenerateHashesSync:
    def test_generate_hashes_sync_returns_dict(self, manager):
        result = manager.generate_hashes_sync("hello")
        assert "sha256" in result and "sha512" in result
        assert len(result["sha256"]) == 64

    def test_multi_round_sha512_when_enabled(self):
        pytest.importorskip("cryptography")
        mgr = QuantumSecurityManager(
            quantum_resistant=True,
            encryption_key="test-encryption-key-32-chars-min!!",
        )
        result = mgr.generate_hashes_sync("hello")
        assert "multi_round_sha512" in result


class TestVerifyIntegritySync:
    def test_verify_integrity_sync_success(self, manager):
        original = "data"
        enc = manager.encrypt_sync(original)
        hashes = manager.generate_hashes_sync(original)
        result = manager.verify_integrity_sync(original, enc, hashes)
        assert result["valid"] is True