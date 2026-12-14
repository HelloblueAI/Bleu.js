"""
Security features for Bleu.js.

Symmetric encryption uses Fernet (authenticated encryption from the
``cryptography`` package). Integrity checks compare content hashes and
authenticated ciphertext; tampering fails verification or decrypt.

Bleu.js does NOT provide post-quantum cryptography. There is no NIST PQC
(e.g. Kyber/Dilithium) here. Multi-round SHA-512 hashing when
``quantum_resistant=True`` is optional classical hardening only; the parameter
name is retained for API compatibility and must not be read as a PQ claim.
IBM Quantum / Qiskit extras are quantum *computing* tools, not PQ crypto.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import secrets
from typing import Any

logger = logging.getLogger(__name__)


class SecurityError(Exception):
    """Base class for Bleu.js security errors."""


class CryptographyRequiredError(SecurityError):
    """Raised when the cryptography library is required but not installed."""


class InsecureEncryptionDisabledError(SecurityError):
    """Raised when a legacy unsafe code path would have run."""


class InvalidEncryptionKeyError(SecurityError):
    """Raised when ``encryption_key`` is not a valid Fernet key."""


def generate_fernet_key() -> str:
    """
    Generate a new Fernet key suitable for :class:`QuantumSecurityManager`.

    Store the result in a secret manager or environment variable; do not use
    passphrases or human-chosen strings as keys.
    """
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode("ascii")


def _load_fernet_key(encryption_key: str | bytes) -> bytes:
    """Validate and return a Fernet key (url-safe base64, 32 decoded bytes)."""
    if isinstance(encryption_key, str):
        key_bytes = encryption_key.strip().encode("ascii")
    else:
        key_bytes = encryption_key
    try:
        from cryptography.fernet import Fernet

        Fernet(key_bytes)
        return key_bytes
    except (TypeError, ValueError) as exc:
        raise InvalidEncryptionKeyError(
            "encryption_key must be a Fernet key from Fernet.generate_key() "
            "or bleujs.security.generate_fernet_key() (url-safe base64, "
            "32 bytes). Passphrases and SHA-256-derived keys are not accepted."
        ) from exc


_NON_STRING_JSON_KEY_ERROR = "JSON object keys must be strings at every nesting level"
_CIRCULAR_JSON_ERROR = "JSON payload contains a circular reference"
_MAX_CANONICAL_JSON_DEPTH = 512
_MAX_DEPTH_JSON_ERROR = (
    f"JSON payload exceeds maximum nesting depth ({_MAX_CANONICAL_JSON_DEPTH})"
)


def _validate_string_dict_keys(data: Any) -> None:
    """
    Require str keys on all dicts; reject cycles and excessive nesting.

    Uses an iterative walk with an active-path set (``id()`` on enter/exit) so
    shared non-circular subgraphs remain valid.
    """
    stack: list[tuple[str, Any]] = [("enter", data)]
    active_path: set[int] = set()
    depth = 0

    while stack:
        phase, obj = stack.pop()
        if phase == "exit":
            if isinstance(obj, (dict, list, tuple)):
                active_path.discard(id(obj))
                depth -= 1
            continue

        if isinstance(obj, dict):
            if depth >= _MAX_CANONICAL_JSON_DEPTH:
                raise SecurityError(_MAX_DEPTH_JSON_ERROR)
            container_id = id(obj)
            if container_id in active_path:
                raise SecurityError(_CIRCULAR_JSON_ERROR)
            active_path.add(container_id)
            depth += 1
            stack.append(("exit", obj))
            for key, value in reversed(list(obj.items())):
                if not isinstance(key, str):
                    raise SecurityError(_NON_STRING_JSON_KEY_ERROR)
                if isinstance(value, (dict, list, tuple)):
                    stack.append(("enter", value))
        elif isinstance(obj, (list, tuple)):
            if depth >= _MAX_CANONICAL_JSON_DEPTH:
                raise SecurityError(_MAX_DEPTH_JSON_ERROR)
            container_id = id(obj)
            if container_id in active_path:
                raise SecurityError(_CIRCULAR_JSON_ERROR)
            active_path.add(container_id)
            depth += 1
            stack.append(("exit", obj))
            for item in reversed(obj):
                if isinstance(item, (dict, list, tuple)):
                    stack.append(("enter", item))


def _map_json_serialization_error(exc: BaseException, data: Any) -> SecurityError:
    message = str(exc).lower()
    if isinstance(exc, RecursionError):
        return SecurityError(_MAX_DEPTH_JSON_ERROR)
    if isinstance(data, float) and (math.isnan(data) or math.isinf(data)):
        return SecurityError("JSON payload must not contain NaN or Infinity")
    if "nan" in message or "infinity" in message or "out of range float" in message:
        return SecurityError("JSON payload must not contain NaN or Infinity")
    if "circular" in message:
        return SecurityError(_CIRCULAR_JSON_ERROR)
    if "not iterable" in message or "not supported" in message:
        return SecurityError(_NON_STRING_JSON_KEY_ERROR)
    if isinstance(exc, TypeError) and "bytes" in message:
        return SecurityError("JSON payload must not contain bytes objects")
    return SecurityError(f"Payload is not JSON-serializable: {exc}")


def _canonical_json_text(data: Any) -> str:
    """
    Canonical JSON for encrypt, hash, and integrity comparison.

    All dict keys must be strings (validated before dump). Equal dicts with
    different key order produce identical output.
    """
    try:
        _validate_string_dict_keys(data)
        return json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
            default=_canonical_json_default,
        )
    except SecurityError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise _map_json_serialization_error(exc, data) from exc


def _canonical_json_default(obj: Any) -> Any:
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        raise SecurityError("JSON payload must not contain NaN or Infinity")
    if isinstance(obj, (bytes, bytearray, memoryview)):
        raise SecurityError("JSON payload must not contain bytes objects")
    return str(obj)


def _payloads_equal(a: Any, b: Any) -> bool:
    return _canonical_json_text(a) == _canonical_json_text(b)


class QuantumSecurityManager:
    """
    Manage encryption and hashing for Bleu.js.

    **Encryption:** Fernet when ``cryptography`` is installed. Supply
    ``encryption_key`` as the string from ``generate_fernet_key()`` or
    ``Fernet.generate_key().decode()``; passphrases are rejected. Without
    ``cryptography``, encrypt and decrypt raise ``CryptographyRequiredError``.
    ``encryption_level`` (including ``\"military\"``) does not change the
    cipher — both levels use Fernet.

    **Multi-round SHA-512:** Optional extra hashing rounds when
    ``quantum_resistant=True`` (classical hardening only). Bleu.js does NOT
    provide post-quantum cryptography; this flag is not NIST PQC.

    Sync wrappers: ``encrypt_sync``, ``decrypt_sync``, ``generate_hashes_sync``,
    ``verify_integrity_sync``.
    """

    FERNET_ALGORITHM_LABEL = "Fernet"

    def __init__(
        self,
        encryption_level: str = "standard",
        quantum_resistant: bool = False,
        encryption_key: str | bytes | None = None,
        **kwargs,
    ):
        """Initialize security manager."""
        self.encryption_level = encryption_level
        self.quantum_resistant = quantum_resistant
        self.config = kwargs

        self.cryptography_available = self._check_cryptography()
        self._fernet_key: bytes | None = None
        if self.cryptography_available:
            if encryption_key is not None:
                self._fernet_key = _load_fernet_key(encryption_key)
            else:
                from cryptography.fernet import Fernet

                self._fernet_key = Fernet.generate_key()

        logger.info("Initialized QuantumSecurityManager")
        logger.info("Encryption level: %s", encryption_level)
        logger.info("Multi-round SHA-512 hashes: %s", quantum_resistant)

    def _check_cryptography(self) -> bool:
        try:
            import cryptography  # noqa: F401

            logger.info("Cryptography library available")
            return True
        except ImportError:
            logger.warning(
                "Cryptography library not installed. "
                "Install with: pip install cryptography"
            )
            return False

    def _require_fernet(self):
        if not self.cryptography_available or self._fernet_key is None:
            raise CryptographyRequiredError(
                "Encryption requires the 'cryptography' package. "
                "Install with: pip install cryptography"
            )
        from cryptography.fernet import Fernet

        return Fernet(self._fernet_key)

    def _payload_encrypt(self, data_str: str) -> str:
        cipher = self._require_fernet()
        token = cipher.encrypt(data_str.encode("utf-8"))
        return token.decode("ascii")

    def _payload_decrypt(self, token_str: str) -> str:
        cipher = self._require_fernet()
        from cryptography.fernet import InvalidToken

        try:
            return cipher.decrypt(token_str.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise SecurityError(
                "Ciphertext authentication failed (tampered or wrong key)"
            ) from exc

    def _json_loads_secure(self, plain: str) -> Any:
        try:
            return json.loads(plain)
        except json.JSONDecodeError as exc:
            raise SecurityError("Decrypted payload is not valid JSON") from exc

    async def encrypt(
        self, data: Any, quantum_resistant: bool = True, **kwargs
    ) -> dict[str, Any]:
        """
        Encrypt data using Fernet authenticated encryption.

        Args:
            data: JSON-serializable data to encrypt
            quantum_resistant: Included in result metadata when multi-round
                hashes are enabled on the manager (does not change cipher)

        Returns:
            Dict with ``encrypted``, ``data`` (Fernet token string), and metadata.
        """
        logger.info("Encrypting data...")
        try:
            data_str = _canonical_json_text(data)
            encrypted_token = self._payload_encrypt(data_str)
            result = {
                "encrypted": True,
                "data": encrypted_token,
                "encryption_level": self.encryption_level,
                "multi_round_sha512_hashes": bool(
                    quantum_resistant and self.quantum_resistant
                ),
                "algorithm": self.FERNET_ALGORITHM_LABEL,
            }
            logger.info("Data encrypted successfully")
            return result
        except SecurityError:
            raise
        except Exception as e:
            logger.error("Encryption failed: %s", e)
            return {
                "encrypted": False,
                "error": str(e),
            }

    async def decrypt(self, encrypted_payload: dict[str, Any], **kwargs) -> Any:
        """
        Decrypt a payload produced by :meth:`encrypt`.

        Args:
            encrypted_payload: Dict with ``data`` (Fernet token string).

        Returns:
            Original JSON-deserialized object.
        """
        if not encrypted_payload.get("encrypted"):
            raise SecurityError("Payload is not marked as encrypted")
        token = encrypted_payload.get("data")
        if not isinstance(token, str):
            raise SecurityError("Missing or invalid ciphertext in payload")
        plain = self._payload_decrypt(token)
        return self._json_loads_secure(plain)

    def decrypt_sync(self, encrypted_payload: dict[str, Any], **kwargs: Any) -> Any:
        """Synchronous wrapper for :meth:`decrypt`."""
        return asyncio.run(self.decrypt(encrypted_payload, **kwargs))

    async def generate_hashes(
        self, data: Any, algorithm: str = "sha256", **kwargs
    ) -> dict[str, str]:
        """Generate SHA-256 / SHA-512 hashes (and optional multi-round SHA-512)."""
        logger.info("Generating hashes (algorithm=%s)...", algorithm)
        try:
            data_str = _canonical_json_text(data)
            encoded = data_str.encode("utf-8")

            hashes = {
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "sha512": hashlib.sha512(encoded).hexdigest(),
            }

            if self.quantum_resistant:
                hashes["multi_round_sha512"] = self._multi_round_sha512(data_str)

            logger.info("Hashes generated successfully")
            return hashes
        except SecurityError:
            raise
        except Exception as e:
            logger.error("Hash generation failed: %s", e)
            return {"error": str(e)}

    def _multi_round_sha512(self, data_str: str) -> str:
        """Multi-round SHA-512 (hardening only; not NIST PQC)."""
        hash_value = data_str.encode("utf-8")
        for _ in range(10):
            hash_value = hashlib.sha512(hash_value).digest()
        return hash_value.hex()

    def encrypt_sync(
        self, data: Any, quantum_resistant: bool = True, **kwargs: Any
    ) -> dict[str, Any]:
        """Synchronous wrapper for :meth:`encrypt`."""
        return asyncio.run(
            self.encrypt(data, quantum_resistant=quantum_resistant, **kwargs)
        )

    def generate_hashes_sync(
        self, data: Any, algorithm: str = "sha256", **kwargs: Any
    ) -> dict[str, str]:
        """Synchronous wrapper for :meth:`generate_hashes`."""
        return asyncio.run(self.generate_hashes(data, algorithm=algorithm, **kwargs))

    def verify_integrity_sync(
        self,
        original_data: Any,
        encrypted_data: dict[str, Any],
        hashes: dict[str, str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Synchronous wrapper for :meth:`verify_integrity`."""
        return asyncio.run(
            self.verify_integrity(original_data, encrypted_data, hashes, **kwargs)
        )

    async def verify_integrity(
        self,
        original_data: Any,
        encrypted_data: dict[str, Any],
        hashes: dict[str, str],
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Verify hashes and that ciphertext decrypts to ``original_data``.
        """
        logger.info("Verifying data integrity...")
        try:
            new_hashes = await self.generate_hashes(original_data)
            hash_ok = hashes.get("sha256") == new_hashes.get("sha256")

            ciphertext_ok = False
            decrypt_error: str | None = None
            if encrypted_data.get("encrypted") and isinstance(
                encrypted_data.get("data"), str
            ):
                try:
                    decrypted = await self.decrypt(encrypted_data)
                    ciphertext_ok = _payloads_equal(decrypted, original_data)
                except SecurityError as exc:
                    msg = str(exc)
                    if (
                        _NON_STRING_JSON_KEY_ERROR in msg
                        or _CIRCULAR_JSON_ERROR in msg
                        or "maximum nesting depth" in msg
                        or "NaN" in msg
                        or "bytes objects" in msg
                    ):
                        raise
                    decrypt_error = msg
                    ciphertext_ok = False

            valid = bool(hash_ok and ciphertext_ok)
            integrity_check: dict[str, Any] = {
                "valid": valid,
                "hash_match": hash_ok,
                "ciphertext_match": ciphertext_ok,
                "algorithm": self.FERNET_ALGORITHM_LABEL,
                "timestamp": str(secrets.randbits(64)),
            }
            if decrypt_error:
                integrity_check["decrypt_error"] = decrypt_error

            if valid:
                logger.info("Data integrity verified")
            else:
                logger.warning("Data integrity check failed")

            return integrity_check
        except SecurityError:
            raise
        except Exception as e:
            logger.error("Integrity verification failed: %s", e)
            return {
                "valid": False,
                "error": str(e),
            }

    def generate_secure_token(self, length: int = 32) -> str:
        """Generate a URL-safe random token."""
        token = secrets.token_urlsafe(length)
        logger.info("Secure token generated")
        return token

    def __repr__(self) -> str:
        return (
            f"QuantumSecurityManager(level={self.encryption_level!r}, "
            f"multi_round_sha512={self.quantum_resistant})"
        )


__all__ = [
    "CryptographyRequiredError",
    "InsecureEncryptionDisabledError",
    "InvalidEncryptionKeyError",
    "QuantumSecurityManager",
    "SecurityError",
    "generate_fernet_key",
]
