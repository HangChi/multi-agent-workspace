"""零外部依赖 RFC 6238 / RFC 4226 TOTP 与一次性备用恢复码实现（054）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6
_BACKUP_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_totp_secret(num_bytes: int = 20) -> str:
    """生成标准 Base32（无填充）TOTP 密钥（默认 160-bit）。"""
    raw = secrets.token_bytes(num_bytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _decode_base32_secret(secret: str) -> bytes:
    normalized = secret.strip().replace(" ", "").upper()
    pad = (-len(normalized)) % 8
    return base64.b32decode(normalized + ("=" * pad), casefold=True)


def generate_totp_code(
    secret: str,
    *,
    for_time: int | None = None,
    period: int = TOTP_PERIOD_SECONDS,
    digits: int = TOTP_DIGITS,
) -> str:
    """按 RFC 6238（HMAC-SHA1，30s 窗口，6 位）生成指定时刻的 TOTP 动态口令。"""
    ts = int(time.time()) if for_time is None else int(for_time)
    counter = ts // period
    key = _decode_base32_secret(secret)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)


def verify_totp_code(
    secret: str,
    code: str,
    *,
    for_time: int | None = None,
    valid_window: int = 1,
    period: int = TOTP_PERIOD_SECONDS,
) -> bool:
    """校验 6 位 TOTP 口令，默认容忍前后 ±1 个时间步长（±30 秒）时钟微偏。"""
    cleaned = (code or "").strip().replace(" ", "").replace("-", "")
    if len(cleaned) != TOTP_DIGITS or not cleaned.isdigit():
        return False
    ts = int(time.time()) if for_time is None else int(for_time)
    try:
        for step_offset in range(-valid_window, valid_window + 1):
            expected = generate_totp_code(
                secret,
                for_time=ts + step_offset * period,
                period=period,
            )
            if hmac.compare_digest(expected, cleaned):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def build_otpauth_uri(
    *, secret: str, email: str, issuer: str = "Agent Workbench"
) -> str:
    """构造标准 `otpauth://totp/...` 绑定 URI，兼容主流认证器应用。"""
    label = f"{quote(issuer)}:{quote(email)}"
    return (
        f"otpauth://totp/{label}"
        f"?secret={quote(secret)}&issuer={quote(issuer)}&algorithm=SHA1"
        f"&digits={TOTP_DIGITS}&period={TOTP_PERIOD_SECONDS}"
    )


def generate_backup_codes(count: int = 8) -> list[str]:
    """生成 `count` 个一次性备用恢复码（形如 `XXXX-XXXX`）。"""
    codes: list[str] = []
    for _ in range(count):
        part1 = "".join(secrets.choice(_BACKUP_CODE_ALPHABET) for _ in range(4))
        part2 = "".join(secrets.choice(_BACKUP_CODE_ALPHABET) for _ in range(4))
        codes.append(f"{part1}-{part2}")
    return codes


def _normalize_backup_code(code: str) -> str:
    return (code or "").strip().upper().replace("-", "").replace(" ", "")


def _hash_single_backup_code(code: str, salt_hex: str) -> str:
    norm = _normalize_backup_code(code)
    digest = hashlib.sha256(f"{salt_hex}:{norm}".encode()).hexdigest()
    return f"{salt_hex}${digest}"


def hash_backup_codes(codes: list[str]) -> list[str]:
    """对明文备用恢复码逐条加随机盐哈希，落库不存明文。"""
    hashed: list[str] = []
    for code in codes:
        salt = secrets.token_hex(8)
        hashed.append(_hash_single_backup_code(code, salt))
    return hashed


def consume_backup_code(
    candidate: str, stored_hashes: list[str] | None
) -> tuple[bool, list[str]]:
    """校验并消费一个备用恢复码，返回 `(是否命中, 剩余哈希列表)`。"""
    if not stored_hashes or not candidate:
        return False, list(stored_hashes or [])
    remaining: list[str] = []
    matched = False
    for entry in stored_hashes:
        if not matched and "$" in entry:
            salt, expected_digest = entry.split("$", 1)
            computed = _hash_single_backup_code(candidate, salt).split("$", 1)[1]
            if hmac.compare_digest(computed, expected_digest):
                matched = True
                continue
        remaining.append(entry)
    return matched, remaining
