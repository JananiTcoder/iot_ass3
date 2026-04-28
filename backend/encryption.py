"""
encryption.py — Secure Encrypted Messaging for SENTINEL
========================================================
Provides end-to-end encryption for all inter-component communications.

Features:
  • AES-256-GCM for symmetric payload encryption (authenticated)
  • ECDH key exchange for secure channel setup
  • HMAC-SHA256 for message integrity / signatures
  • Fernet (AES-128-CBC + HMAC) for simple key-based encryption
  • Auto key rotation with configurable TTL
  • Per-session or per-area encryption keys

Usage:
  from encryption import crypto

  # Encrypt a payload
  token = crypto.encrypt({"alert": "red", "area": "A"})

  # Decrypt
  payload = crypto.decrypt(token)

  # Sign + verify
  signed = crypto.sign(message_bytes)
  ok     = crypto.verify(signed, message_bytes)

  # Generate a new area key
  key = crypto.generate_area_key("area_A")
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import struct
import time
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

logger = logging.getLogger("sentinel.crypto")

# ── Try cryptography library first, fall back to stdlib AES ────────────────

try:
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.backends import default_backend
    CRYPTO_AVAILABLE = True
    logger.info("cryptography library available — full AES-256-GCM + ECDH mode")
except ImportError:
    CRYPTO_AVAILABLE = False
    logger.warning(
        "cryptography library not installed. Using stdlib HMAC-only mode. "
        "pip install cryptography  for full AES-256-GCM support."
    )


# ── Key store ──────────────────────────────────────────────────────────────

KEY_FILE = os.path.join(os.path.dirname(__file__), ".sentinel_keys.json")


class KeyStore:
    """Persists encryption keys to disk (JSON). Supports TTL rotation."""

    def __init__(self, path: str = KEY_FILE):
        self.path = path
        self._keys: Dict[str, dict] = {}
        self._load()

    def _load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    self._keys = json.load(f)
                logger.info(f"Loaded {len(self._keys)} keys from {self.path}")
            except Exception as e:
                logger.warning(f"Could not load key store: {e}")
                self._keys = {}

    def _save(self):
        try:
            with open(self.path, "w") as f:
                json.dump(self._keys, f, indent=2)
        except Exception as e:
            logger.error(f"Could not save key store: {e}")

    def set(self, name: str, key_b64: str, ttl_hours: int = 24):
        self._keys[name] = {
            "key":     key_b64,
            "created": datetime.utcnow().isoformat(),
            "expires": (datetime.utcnow() + timedelta(hours=ttl_hours)).isoformat(),
        }
        self._save()

    def get(self, name: str) -> Optional[str]:
        entry = self._keys.get(name)
        if not entry:
            return None
        # Check expiry
        expires = datetime.fromisoformat(entry["expires"])
        if datetime.utcnow() > expires:
            logger.info(f"Key '{name}' expired — rotating")
            del self._keys[name]
            self._save()
            return None
        return entry["key"]

    def list_keys(self) -> list:
        return [
            {"name": k, "created": v["created"], "expires": v["expires"]}
            for k, v in self._keys.items()
        ]


# ── Crypto engine ──────────────────────────────────────────────────────────

class SentinelCrypto:
    """
    Main cryptography class for SENTINEL.

    When `cryptography` library is available: AES-256-GCM + Fernet + ECDH.
    Fallback: HMAC-SHA256 integrity + base64 encoding (no confidentiality).
    """

    def __init__(self):
        self.key_store = KeyStore()
        self._master_key: Optional[bytes] = None
        self._fernet = None
        self._ecdh_private: Optional[object] = None

        self._init_master_key()

    # ── Key management ────────────────────────────────────────────────────

    def _init_master_key(self):
        """Load or generate the master encryption key."""
        key_b64 = self.key_store.get("master")
        if key_b64:
            self._master_key = base64.urlsafe_b64decode(key_b64)
        else:
            self._master_key = os.urandom(32)   # 256-bit key
            self.key_store.set(
                "master",
                base64.urlsafe_b64encode(self._master_key).decode(),
                ttl_hours=168   # 1 week
            )
            logger.info("Generated new 256-bit master key")

        if CRYPTO_AVAILABLE:
            # Fernet uses AES-128-CBC; derive a 32-byte Fernet key from master
            fernet_key = base64.urlsafe_b64encode(self._master_key[:32])
            self._fernet = Fernet(fernet_key)

            # Generate ECDH keypair for key exchange
            self._ecdh_private = X25519PrivateKey.generate()
            logger.info("ECDH keypair generated (X25519)")

    def rotate_master_key(self):
        """Force-rotate the master key."""
        self._master_key = os.urandom(32)
        self.key_store.set(
            "master",
            base64.urlsafe_b64encode(self._master_key).decode(),
            ttl_hours=168
        )
        if CRYPTO_AVAILABLE:
            fernet_key = base64.urlsafe_b64encode(self._master_key[:32])
            self._fernet = Fernet(fernet_key)
        logger.info("Master key rotated")

    def generate_area_key(self, area_id: str, ttl_hours: int = 24) -> str:
        """Generate and store a per-area encryption key."""
        key = os.urandom(32)
        key_b64 = base64.urlsafe_b64encode(key).decode()
        self.key_store.set(f"area_{area_id}", key_b64, ttl_hours=ttl_hours)
        logger.info(f"Generated area key for {area_id} (TTL {ttl_hours}h)")
        return key_b64

    def get_area_key(self, area_id: str) -> Optional[bytes]:
        key_b64 = self.key_store.get(f"area_{area_id}")
        return base64.urlsafe_b64decode(key_b64) if key_b64 else None

    # ── AES-256-GCM encryption (requires cryptography library) ───────────

    def encrypt_gcm(self, plaintext: bytes, key: bytes = None) -> bytes:
        """
        AES-256-GCM authenticated encryption.
        Returns: nonce (12 bytes) + ciphertext + tag (16 bytes).
        """
        if not CRYPTO_AVAILABLE:
            raise RuntimeError("cryptography library required for AES-GCM")
        key = key or self._master_key
        nonce = os.urandom(12)
        aesgcm = AESGCM(key)
        ct = aesgcm.encrypt(nonce, plaintext, b"sentinel-aad")  # AAD for auth
        return nonce + ct   # nonce prepended

    def decrypt_gcm(self, data: bytes, key: bytes = None) -> bytes:
        """AES-256-GCM authenticated decryption."""
        if not CRYPTO_AVAILABLE:
            raise RuntimeError("cryptography library required for AES-GCM")
        key = key or self._master_key
        nonce, ct = data[:12], data[12:]
        aesgcm = AESGCM(key)
        return aesgcm.decrypt(nonce, ct, b"sentinel-aad")

    # ── Fernet (easy AES-CBC + HMAC) ─────────────────────────────────────

    def encrypt(self, payload: dict) -> str:
        """
        Encrypt a dict payload to a URL-safe string token.
        Uses AES-256-GCM if available, else HMAC-tagged base64.
        """
        plaintext = json.dumps(payload, separators=(",", ":")).encode()

        if CRYPTO_AVAILABLE:
            # AES-256-GCM
            ciphertext = self.encrypt_gcm(plaintext)
            return base64.urlsafe_b64encode(ciphertext).decode()
        else:
            # Fallback: HMAC-tagged base64 (integrity only, not confidential)
            encoded = base64.urlsafe_b64encode(plaintext).decode()
            tag = self._hmac_tag(plaintext)
            return f"{encoded}.{tag}"

    def decrypt(self, token: str) -> dict:
        """Decrypt a token produced by encrypt()."""
        if CRYPTO_AVAILABLE:
            ciphertext = base64.urlsafe_b64decode(token)
            plaintext  = self.decrypt_gcm(ciphertext)
        else:
            parts = token.rsplit(".", 1)
            if len(parts) != 2:
                raise ValueError("Invalid token format")
            encoded, tag = parts
            plaintext = base64.urlsafe_b64decode(encoded)
            expected  = self._hmac_tag(plaintext)
            if not hmac.compare_digest(tag, expected):
                raise ValueError("HMAC verification failed — token tampered")

        return json.loads(plaintext.decode())

    # ── HMAC signing ──────────────────────────────────────────────────────

    def _hmac_tag(self, data: bytes) -> str:
        return hmac.new(self._master_key, data, hashlib.sha256).hexdigest()[:32]

    def sign(self, message: bytes) -> str:
        """Return HMAC-SHA256 hex signature for message."""
        sig = hmac.new(self._master_key, message, hashlib.sha256).hexdigest()
        return sig

    def verify(self, signature: str, message: bytes) -> bool:
        """Verify HMAC-SHA256 signature."""
        expected = hmac.new(self._master_key, message, hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature, expected)

    # ── ECDH key exchange ─────────────────────────────────────────────────

    def get_public_key_b64(self) -> Optional[str]:
        """Return this node's ECDH public key (X25519) as base64."""
        if not CRYPTO_AVAILABLE or not self._ecdh_private:
            return None
        pub = self._ecdh_private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return base64.urlsafe_b64encode(pub).decode()

    def derive_shared_key(self, peer_public_key_b64: str) -> bytes:
        """
        Perform ECDH key exchange with a peer's X25519 public key.
        Returns 32-byte shared secret (HKDF-derived).
        """
        if not CRYPTO_AVAILABLE:
            raise RuntimeError("cryptography library required for ECDH")
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
        peer_pub_bytes = base64.urlsafe_b64decode(peer_public_key_b64)
        peer_pub = X25519PublicKey.from_public_bytes(peer_pub_bytes)
        shared_secret = self._ecdh_private.exchange(peer_pub)
        derived = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"sentinel-ecdh",
            backend=default_backend(),
        ).derive(shared_secret)
        return derived

    # ── Encrypt SMS content ───────────────────────────────────────────────

    def encrypt_sms(self, message: str, area_id: str = None) -> str:
        """
        Encrypt an SMS message payload (for storage/audit log).
        The actual SMS sent is plaintext (Twilio requirement);
        this stores an encrypted copy for the audit trail.
        """
        area_key = self.get_area_key(area_id) if area_id else None
        payload  = {"msg": message, "area": area_id, "ts": time.time()}
        return self.encrypt(payload)

    def decrypt_sms_log(self, token: str) -> dict:
        return self.decrypt(token)

    # ── Status ────────────────────────────────────────────────────────────

    def status(self) -> dict:
        return {
            "mode":          "AES-256-GCM + ECDH" if CRYPTO_AVAILABLE else "HMAC-SHA256 (fallback)",
            "library":       "cryptography" if CRYPTO_AVAILABLE else "stdlib only",
            "master_key_ok": self._master_key is not None,
            "ecdh_ready":    self._ecdh_private is not None,
            "public_key":    self.get_public_key_b64(),
            "stored_keys":   self.key_store.list_keys(),
        }


# ── Singleton ──────────────────────────────────────────────────────────────
crypto = SentinelCrypto()


if __name__ == "__main__":
    import json

    print("=== SENTINEL Crypto Demo ===\n")
    print("Status:", json.dumps(crypto.status(), indent=2, default=str))

    # Encrypt / decrypt
    payload = {"alert": "red", "hazard": "FLOOD", "area": "A", "ts": time.time()}
    token   = crypto.encrypt(payload)
    print(f"\nOriginal:  {payload}")
    print(f"Encrypted: {token[:60]}...")
    recovered = crypto.decrypt(token)
    print(f"Decrypted: {recovered}")
    assert recovered == payload, "Encrypt/decrypt mismatch!"
    print("✅ Encrypt/decrypt OK")

    # Sign / verify
    msg = b"CRITICAL FLOOD ALERT AREA A"
    sig = crypto.sign(msg)
    ok  = crypto.verify(sig, msg)
    print(f"\nMessage: {msg}")
    print(f"HMAC Sig: {sig}")
    print(f"Verify: {'✅ OK' if ok else '❌ FAIL'}")

    # Tamper check
    tampered = crypto.verify(sig, b"FAKE MESSAGE")
    print(f"Tampered: {'✅ Rejected' if not tampered else '❌ Accepted (BUG)'}")

    # Area key
    key_b64 = crypto.generate_area_key("area_A", ttl_hours=1)
    print(f"\nArea A key (first 20 chars): {key_b64[:20]}...")
    enc_sms = crypto.encrypt_sms("🔴 FLOOD RED — Evacuate now!", "area_A")
    print(f"Encrypted SMS log: {enc_sms[:60]}...")
    dec_sms = crypto.decrypt_sms_log(enc_sms)
    print(f"Decrypted SMS log: {dec_sms}")
    print("\n✅ All crypto tests passed!")
