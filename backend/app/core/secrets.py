"""Small encrypted-secret boundary for external MCP and LLM provider credentials.

The database stores only the Fernet token and key version. Callers receive a
write-only input and must decrypt only immediately before an outbound request.

Supports multi-version keyring rotation (P2): encrypts with the primary/latest
key version while decrypting any historical key version present in the keyring.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken


@dataclass(frozen=True)
class EncryptedCredential:
    ciphertext: str
    key_version: str = "v1"


def _derive_fernet(key_material: str) -> Fernet:
    if len(key_material) < 8:
        raise ValueError("credential key material is too short")
    digest = hashlib.sha256(key_material.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


class CredentialCipher:
    """Encrypt/decrypt credentials using a versioned Fernet keyring."""

    key_version = "v1"

    def __init__(
        self,
        key_material: str,
        *,
        key_version: str = "v1",
        extra_keys: dict[str, str] | None = None,
    ) -> None:
        self._fernet = _derive_fernet(key_material)
        self.key_version = key_version
        self._keys: dict[str, Fernet] = {key_version: self._fernet}
        for ver, mat in (extra_keys or {}).items():
            clean_ver = ver.strip()
            if clean_ver and clean_ver not in self._keys:
                self._keys[clean_ver] = _derive_fernet(mat)

    @classmethod
    def from_settings(
        cls, primary_key: str, keyring_spec: str = ""
    ) -> CredentialCipher:
        """从配置构造多版本密钥环：优先解析 `v2:secret2,v1:secret1`（首项为加密主版本）。"""
        entries: list[tuple[str, str]] = []
        for raw_item in (keyring_spec or "").split(","):
            item = raw_item.strip()
            if not item or ":" not in item:
                continue
            ver, _, secret = item.partition(":")
            ver = ver.strip()
            secret = secret.strip()
            if ver and secret:
                entries.append((ver, secret))
        if not entries:
            return cls(primary_key, key_version="v1")
        active_ver, active_secret = entries[0]
        extras = {ver: sec for ver, sec in entries[1:]}
        if "v1" not in extras and active_ver != "v1" and len(primary_key) >= 8:
            extras["v1"] = primary_key
        return cls(active_secret, key_version=active_ver, extra_keys=extras)

    def supports_version(self, version: str) -> bool:
        return version in self._keys

    def supported_versions(self) -> list[str]:
        """返回当前密钥环已加载的全部版本号（首位为主加密版本）。"""
        return list(self._keys.keys())

    def encrypt(self, value: str) -> EncryptedCredential:
        if not value:
            raise ValueError("credential value must not be empty")
        return EncryptedCredential(
            ciphertext=self._fernet.encrypt(value.encode("utf-8")).decode("ascii"),
            key_version=self.key_version,
        )

    def decrypt(self, value: EncryptedCredential) -> str:
        ver = value.key_version or "v1"
        fernet = self._keys.get(ver)
        if fernet is None:
            raise ValueError(f"credential key version unavailable: {ver}")
        try:
            return fernet.decrypt(value.ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError, ValueError) as exc:
            raise ValueError("credential decrypt failed") from exc

    def rotate(self, _old: EncryptedCredential, new_value: str) -> EncryptedCredential:
        return self.encrypt(new_value)
