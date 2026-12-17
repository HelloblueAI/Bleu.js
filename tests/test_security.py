"""
Tests for Bleu.js security module (QuantumSecurityManager, sync wrappers).
"""

from __future__ import annotations

import pytest

try:
    from bleujs.security import (
        _MAX_CANONICAL_JSON_DEPTH,
        CryptographyRequiredError,
        InvalidEncryptionKeyError,
        QuantumSecurityManager,
        SecurityError,
        generate_fernet_key,
    )

    SECURITY_AVAILABLE = True
except ImportError:
    SECURITY_AVAILABLE = False


@pytest.fixture
def fernet_key():
    pytest.importorskip("cryptography")
    return generate_fernet_key()


@pytest.fixture
def manager(fernet_key):
    """QuantumSecurityManager with a valid Fernet key."""
    if not SECURITY_AVAILABLE:
        pytest.skip("bleujs.security not available")
    return QuantumSecurityManager(
        encryption_level="standard",
        quantum_resistant=False,
        encryption_key=fernet_key,
    )


class TestFernetKeyValidation:
    def test_rejects_passphrase(self):
        pytest.importorskip("cryptography")
        with pytest.raises(InvalidEncryptionKeyError):
            QuantumSecurityManager(encryption_key="your-secret")

    def test_rejects_sha256_hex(self):
        pytest.importorskip("cryptography")
        with pytest.raises(InvalidEncryptionKeyError):
            QuantumSecurityManager(
                encryption_key="a" * 64,
            )

    def test_accepts_generate_fernet_key(self, fernet_key):
        mgr = QuantumSecurityManager(encryption_key=fernet_key)
        assert mgr.encrypt_sync("ok")["encrypted"] is True


class TestEncryptDecryptRoundTrip:
    def test_encrypt_decrypt_round_trip(self, manager):
        original = {"foo": "bar", "n": 1}
        encrypted = manager.encrypt_sync(original)
        assert encrypted["encrypted"] is True
        assert encrypted["algorithm"] == "Fernet"
        decrypted = manager.decrypt_sync(encrypted)
        assert decrypted == original

    def test_military_level_uses_fernet(self, fernet_key):
        military = QuantumSecurityManager(
            encryption_level="military",
            encryption_key=fernet_key,
        )
        payload = military.encrypt_sync("secret")
        assert payload["algorithm"] == "Fernet"
        assert military.decrypt_sync(payload) == "secret"

    def test_different_keys_fail_decrypt(self, fernet_key):
        enc = QuantumSecurityManager(encryption_key=fernet_key).encrypt_sync("data")
        other = QuantumSecurityManager(encryption_key=generate_fernet_key())
        with pytest.raises(SecurityError):
            other.decrypt_sync(enc)

    def test_same_key_different_ciphertext_nonces(self, fernet_key):
        mgr = QuantumSecurityManager(encryption_key=fernet_key)
        e1 = mgr.encrypt_sync("same")
        e2 = mgr.encrypt_sync("same")
        assert e1["data"] != e2["data"]
        assert mgr.decrypt_sync(e1) == mgr.decrypt_sync(e2) == "same"


class TestTampering:
    def test_modified_ciphertext_fails_decrypt(self, manager):
        enc = manager.encrypt_sync("tamper-test")
        token = enc["data"]
        tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
        enc["data"] = tampered
        with pytest.raises(SecurityError):
            manager.decrypt_sync(enc)

    def test_garbage_ciphertext_raises_security_error(self, manager):
        with pytest.raises(SecurityError):
            manager.decrypt_sync({"encrypted": True, "data": "not-a-fernet-token"})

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


class TestCanonicalJson:
    def test_key_order_independent_integrity(self, manager):
        original_a = {"b": 1, "a": 2}
        original_b = {"a": 2, "b": 1}
        enc = manager.encrypt_sync(original_a)
        hashes = manager.generate_hashes_sync(original_b)
        result = manager.verify_integrity_sync(original_b, enc, hashes)
        assert result["valid"] is True

    def test_nan_rejected_on_encrypt(self, manager):
        with pytest.raises(SecurityError, match="NaN"):
            manager.encrypt_sync(float("nan"))

    def test_nan_in_dict_rejected(self, manager):
        with pytest.raises(SecurityError, match="NaN"):
            manager.encrypt_sync({"value": float("nan")})

    def test_infinity_rejected(self, manager):
        with pytest.raises(SecurityError, match="Infinity"):
            manager.encrypt_sync(float("inf"))

    def test_nested_dict_reordered_string_keys_verify_ok(self, manager):
        original_a = {"outer": {"z": 1, "y": 2}, "a": [{"b": 2, "a": 1}]}
        original_b = {"a": [{"a": 1, "b": 2}], "outer": {"y": 2, "z": 1}}
        enc = manager.encrypt_sync(original_a)
        hashes = manager.generate_hashes_sync(original_b)
        result = manager.verify_integrity_sync(original_b, enc, hashes)
        assert result["valid"] is True


class TestStringDictKeysRequired:
    """Non-string dict keys must raise SecurityError on all canonical paths."""

    @pytest.mark.parametrize(
        "operation",
        ["encrypt", "generate_hashes", "verify_integrity"],
    )
    @pytest.mark.parametrize(
        "payload",
        [
            {1: "value"},
            {2: "a", "10": "b"},
            {1: "int", "1": "str"},
            {"ok": {99: "nested"}},
            [{"inner": {7: "x"}}],
        ],
        ids=["int_key", "mixed_int_str", "int_and_str_one", "nested", "list_nested"],
    )
    def test_non_string_keys_raise_security_error(self, manager, operation, payload):
        if operation == "encrypt":
            with pytest.raises(SecurityError, match="string"):
                manager.encrypt_sync(payload)
        elif operation == "generate_hashes":
            with pytest.raises(SecurityError, match="string"):
                manager.generate_hashes_sync(payload)
        else:
            enc = manager.encrypt_sync({"safe": "payload"})
            hashes = manager.generate_hashes_sync({"safe": "payload"})
            with pytest.raises(SecurityError, match="string"):
                manager.verify_integrity_sync(payload, enc, hashes)


def _build_dict_cycle() -> dict:
    payload: dict = {}
    payload["self"] = payload
    return payload


def _build_list_cycle() -> list:
    payload: list = []
    payload.append(payload)
    return payload


def _nested_dict_chain(depth: int) -> dict:
    root: dict = {}
    current = root
    for _ in range(depth - 1):
        child: dict = {}
        current["child"] = child
        current = child
    current["leaf"] = True
    return root


class TestJsonCyclesAndDepth:
    def test_self_referencing_dict_raises_security_error(self, manager):
        payload: dict = {}
        payload["self"] = payload
        with pytest.raises(SecurityError, match="circular"):
            manager.encrypt_sync(payload)

    def test_self_referencing_list_raises_security_error(self, manager):
        payload: list = []
        payload.append(payload)
        with pytest.raises(SecurityError, match="circular"):
            manager.encrypt_sync(payload)

    def test_indirect_cycle_raises_security_error(self, manager):
        left: dict = {}
        right = {"back": left}
        left["fwd"] = right
        with pytest.raises(SecurityError, match="circular"):
            manager.encrypt_sync(left)

    def test_shared_subgraph_round_trip_and_verify(self, manager):
        shared = {"token": "value"}
        payload = {"first": shared, "second": shared}
        enc = manager.encrypt_sync(payload)
        decrypted = manager.decrypt_sync(enc)
        hashes = manager.generate_hashes_sync(payload)
        assert manager.verify_integrity_sync(payload, enc, hashes)["valid"] is True
        assert decrypted == payload

    def test_excessive_depth_raises_security_error_not_recursion(self, manager):
        deep = _nested_dict_chain(_MAX_CANONICAL_JSON_DEPTH + 1)
        with pytest.raises(SecurityError, match="nesting depth") as raised:
            manager.encrypt_sync(deep)
        assert not isinstance(raised.value, RecursionError)

    def test_bytes_in_payload_raises_security_error(self, manager):
        with pytest.raises(SecurityError, match="bytes"):
            manager.encrypt_sync({"raw": b"secret"})

    @pytest.mark.parametrize(
        "operation",
        ["encrypt", "generate_hashes", "verify_integrity"],
    )
    @pytest.mark.parametrize(
        "build_payload",
        [_build_dict_cycle, _build_list_cycle],
        ids=["dict_cycle", "list_cycle"],
    )
    def test_cycles_raise_across_operations(self, manager, operation, build_payload):
        payload = build_payload()
        if operation == "encrypt":
            with pytest.raises(SecurityError, match="circular"):
                manager.encrypt_sync(payload)
        elif operation == "generate_hashes":
            with pytest.raises(SecurityError, match="circular"):
                manager.generate_hashes_sync(payload)
        else:
            enc = manager.encrypt_sync({"ok": True})
            hashes = manager.generate_hashes_sync({"ok": True})
            with pytest.raises(SecurityError, match="circular"):
                manager.verify_integrity_sync(payload, enc, hashes)


class TestCryptographyRequired:
    def test_encrypt_without_cryptography_raises(self, monkeypatch, fernet_key):
        if not SECURITY_AVAILABLE:
            pytest.skip("bleujs.security not available")
        mgr = QuantumSecurityManager(encryption_key=fernet_key)
        monkeypatch.setattr(mgr, "cryptography_available", False)
        monkeypatch.setattr(mgr, "_fernet_key", None)
        with pytest.raises(CryptographyRequiredError):
            mgr.encrypt_sync("x")

    def test_decrypt_without_cryptography_raises(self, monkeypatch, fernet_key):
        if not SECURITY_AVAILABLE:
            pytest.skip("bleujs.security not available")
        mgr = QuantumSecurityManager(encryption_key=fernet_key)
        enc = mgr.encrypt_sync("x")
        monkeypatch.setattr(mgr, "cryptography_available", False)
        monkeypatch.setattr(mgr, "_fernet_key", None)
        with pytest.raises(CryptographyRequiredError):
            mgr.decrypt_sync(enc)


class TestVerifyIntegrityNeverUncheckedTrue:
    def test_empty_hashes_and_unencrypted_payload_not_valid(self, manager):
        result = manager.verify_integrity_sync(
            "data", {"encrypted": False, "data": ""}, {}
        )
        assert result["valid"] is False

    def test_wrong_key_ciphertext_not_valid(self, fernet_key):
        a = QuantumSecurityManager(encryption_key=fernet_key)
        b = QuantumSecurityManager(encryption_key=generate_fernet_key())
        original = {"secret": True}
        enc = a.encrypt_sync(original)
        hashes = a.generate_hashes_sync(original)
        result = b.verify_integrity_sync(original, enc, hashes)
        assert result["valid"] is False
        assert result["ciphertext_match"] is False


class TestGenerateHashesSync:
    def test_generate_hashes_sync_returns_dict(self, manager):
        result = manager.generate_hashes_sync("hello")
        assert "sha256" in result and "sha512" in result
        assert len(result["sha256"]) == 64

    def test_multi_round_sha512_when_enabled(self, fernet_key):
        mgr = QuantumSecurityManager(
            quantum_resistant=True,
            encryption_key=fernet_key,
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
