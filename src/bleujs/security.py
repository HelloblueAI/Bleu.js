"""
Security features for Bleu.js.

Symmetric encryption uses Fernet (authenticated encryption from the
``cryptography`` package). Integrity checks compare content hashes and
authenticated ciphertext; tampering fails verification or decrypt.

Multi-round SHA-512 hashing (``quantum_resistant=True``) is optional hardening
only — not NIST PQC (e.g. Kyber/Dilithium).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class SecurityError(Exception):
    """Base class for Bleu.js security errors."""


class CryptographyRequiredError(SecurityError):
    """Raised when the cryptography library is required but not installed."""


class InsecureEncryptionDisabledError(SecurityError):
    """Raised when a legacy unsafe code path would have run."""


def _fernet_key_from_secret(secret: str) -> bytes:
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


class QuantumSecurityManager:
    """
    Manage encryption and hashing for Bleu.js.

    **Encryption:** Fernet when ``cryptography`` is installed (both
    ``standard`` and ``military`` levels). Without ``cryptography``, encrypt
    and decrypt raise ``CryptographyRequiredError``.

    **Multi-round SHA-512:** Optional extra hashing rounds when
    ``quantum_resistant=True`` (hardening only; not NIST PQC).

    Sync wrappers: ``encrypt_sync``, ``decrypt_sync``, ``generate_hashes_sync``,
    ``verify_integrity_sync``.
    """

    FERNET_ALGORITHM_LABEL = "Fernet"

    def __init__(
        self,
        encryption_level: str = "standard",
        quantum_resistant: bool = False,
        encryption_key: Optional[str] = None,
        **kwargs,
    ):
        """Initialize security manager."""
        self.encryption_level = encryption_level
        self.quantum_resistant = quantum_resistant
        self.config = kwargs

        self.cryptography_available = self._check_cryptography()
        self._fernet_key: Optional[bytes] = None
        if self.cryptography_available:
            if encryption_key is not None:
                self._fernet_key = _fernet_key_from_secret(encryption_key)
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
            raise SecurityError("Ciphertext authentication failed (tampered or wrong key)") from exc

    async def encrypt(
        self, data: Any, quantum_resistant: bool = True, **kwargs
    ) -> Dict[str, Any]:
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
            data_str = json.dumps(data, default=str)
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

    async def decrypt(self, encrypted_payload: Dict[str, Any], **kwargs) -> Any:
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
        return json.loads(plain)

    def decrypt_sync(self, encrypted_payload: Dict[str, Any], **kwargs: Any) -> Any:
        """Synchronous wrapper for :meth:`decrypt`."""
        return asyncio.run(self.decrypt(encrypted_payload, **kwargs))

    async def generate_hashes(
        self, data: Any, algorithm: str = "sha256", **kwargs
    ) -> Dict[str, str]:
        """Generate SHA-256 / SHA-512 hashes (and optional multi-round SHA-512)."""
        logger.info("Generating hashes (algorithm=%s)...", algorithm)
        try:
            data_str = json.dumps(data, default=str)
            encoded = data_str.encode("utf-8")

            hashes = {
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "sha512": hashlib.sha512(encoded).hexdigest(),
            }

            if self.quantum_resistant:
                hashes["multi_round_sha512"] = self._multi_round_sha512(data_str)

            logger.info("Hashes generated successfully")
            return hashes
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
    ) -> Dict[str, Any]:
        """Synchronous wrapper for :meth:`encrypt`."""
        return asyncio.run(
            self.encrypt(data, quantum_resistant=quantum_resistant, **kwargs)
        )

    def generate_hashes_sync(
        self, data: Any, algorithm: str = "sha256", **kwargs: Any
    ) -> Dict[str, str]:
        """Synchronous wrapper for :meth:`generate_hashes`."""
        return asyncio.run(self.generate_hashes(data, algorithm=algorithm, **kwargs))

    def verify_integrity_sync(
        self,
        original_data: Any,
        encrypted_data: Dict[str, Any],
        hashes: Dict[str, str],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Synchronous wrapper for :meth:`verify_integrity`."""
        return asyncio.run(
            self.verify_integrity(original_data, encrypted_data, hashes, **kwargs)
        )

    async def verify_integrity(
        self,
        original_data: Any,
        encrypted_data: Dict[str, Any],
        hashes: Dict[str, str],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Verify hashes and that ciphertext decrypts to ``original_data``.
        """
        logger.info("Verifying data integrity...")
        try:
            new_hashes = await self.generate_hashes(original_data)
            hash_ok = hashes.get("sha256") == new_hashes.get("sha256")

            ciphertext_ok = False
            decrypt_error: Optional[str] = None
            if encrypted_data.get("encrypted") and isinstance(
                encrypted_data.get("data"), str
            ):
                try:
                    decrypted = await self.decrypt(encrypted_data)
                    ciphertext_ok = json.dumps(decrypted, default=str) == json.dumps(
                        original_data, default=str
                    )
                except SecurityError as exc:
                    decrypt_error = str(exc)
                    ciphertext_ok = False

            valid = bool(hash_ok and ciphertext_ok)
            integrity_check: Dict[str, Any] = {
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
    "QuantumSecurityManager",
    "SecurityError",
]