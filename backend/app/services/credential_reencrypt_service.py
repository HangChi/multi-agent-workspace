"""多版本密钥环全库凭证重加密（Re-encrypt）与状态巡检服务。

适用场景：
- 运维配置 `MCP_CREDENTIAL_KEYRING="v2:<new_secret>,v1:<old_secret>"` 轮换主密钥后，
  新写入自动使用 `v2`，而历史库内密文仍停留在 `v1`；
- 通过本服务的 `reencrypt_all_credentials(dry_run=True/False)` 扫描全部 9 张加密凭证表
  （共 12 个密文字段），将历史版本密文无停机平滑重加密为当前主版本 `v2`，完成后即可从
  keyring 中安全摘除旧密钥 `v1`。

安全底线：
- 全程绝不打印、记录或返回任何解密明文；
- 单条坏密文或缺失旧版本密钥时仅计入失败明细，不中断其余记录轮换；
- 幂等：已处于主版本的密文直接跳过。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.models.coding_workflow import ProjectGitRepo
from app.models.external_credential import ExternalCredential
from app.models.knowledge_base import KnowledgeSyncSource
from app.models.llm_provider import LlmProvider
from app.models.open_ecosystem import (
    ExternalA2AAgent,
    ImBotIntegration,
    InboundWebhook,
)
from app.models.skills_and_openapi import OpenAPIToolset
from app.models.user import User


@dataclass(frozen=True)
class _ColumnPairTarget:
    table_key: str
    model: Any
    fields: tuple[tuple[str, str], ...]


_COLUMN_PAIR_TARGETS: tuple[_ColumnPairTarget, ...] = (
    _ColumnPairTarget(
        table_key="llm_providers",
        model=LlmProvider,
        fields=(("api_key_ciphertext", "key_version"),),
    ),
    _ColumnPairTarget(
        table_key="external_credentials",
        model=ExternalCredential,
        fields=(("ciphertext", "key_version"),),
    ),
    _ColumnPairTarget(
        table_key="inbound_webhooks",
        model=InboundWebhook,
        fields=(("secret_ciphertext", "secret_key_version"),),
    ),
    _ColumnPairTarget(
        table_key="im_bot_integrations",
        model=ImBotIntegration,
        fields=(
            ("signing_secret_ciphertext", "signing_secret_key_version"),
            ("verification_token_ciphertext", "verification_token_key_version"),
            ("bot_token_ciphertext", "bot_token_key_version"),
        ),
    ),
    _ColumnPairTarget(
        table_key="external_a2a_agents",
        model=ExternalA2AAgent,
        fields=(("credential_ciphertext", "credential_key_version"),),
    ),
    _ColumnPairTarget(
        table_key="project_git_repos",
        model=ProjectGitRepo,
        fields=(("token_ciphertext", "token_key_version"),),
    ),
    _ColumnPairTarget(
        table_key="knowledge_sync_sources",
        model=KnowledgeSyncSource,
        fields=(("auth_token_ciphertext", "auth_token_key_version"),),
    ),
    _ColumnPairTarget(
        table_key="openapi_toolsets",
        model=OpenAPIToolset,
        fields=(("credential_ciphertext", "credential_key_version"),),
    ),
)

ALL_CREDENTIAL_TABLES: tuple[str, ...] = (
    *(t.table_key for t in _COLUMN_PAIR_TARGETS),
    "user_mfa_secrets",
)


def build_default_cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def build_mfa_cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key or settings.jwt_secret,
        settings.mcp_credential_keyring,
    )


def _split_packed_mfa_secret(raw: str) -> tuple[str, str]:
    if ":" in raw:
        ver, _, ct = raw.partition(":")
        return (ver.strip() or "v1"), ct
    return "v1", raw


def _reencrypt_row_fields(
    row: Any,
    fields: tuple[tuple[str, str], ...],
    cipher: CredentialCipher,
    *,
    dry_run: bool,
) -> tuple[int, int, int, list[dict[str, str]]]:
    """返回 `(scanned, rotated, skipped, failures)`。"""
    scanned = 0
    rotated = 0
    skipped = 0
    failures: list[dict[str, str]] = []
    row_id = str(getattr(row, "id", ""))
    target_ver = cipher.key_version

    for ct_attr, ver_attr in fields:
        ct = getattr(row, ct_attr, None)
        if not ct:
            continue
        scanned += 1
        cur_ver = str(getattr(row, ver_attr, None) or "v1")
        if cur_ver == target_ver:
            skipped += 1
            continue
        try:
            plaintext = cipher.decrypt(
                EncryptedCredential(ciphertext=ct, key_version=cur_ver)
            )
            fresh = cipher.encrypt(plaintext)
        except ValueError as exc:
            failures.append(
                {
                    "row_id": row_id,
                    "field": ct_attr,
                    "key_version": cur_ver,
                    "error": str(exc)[:120],
                }
            )
            continue
        if not dry_run:
            setattr(row, ct_attr, fresh.ciphertext)
            setattr(row, ver_attr, fresh.key_version)
        rotated += 1

    return scanned, rotated, skipped, failures


def _reencrypt_user_mfa_row(
    row: Any,
    cipher: CredentialCipher,
    *,
    dry_run: bool,
) -> tuple[int, int, int, list[dict[str, str]]]:
    raw = getattr(row, "mfa_secret_encrypted", None)
    if not raw:
        return 0, 0, 0, []
    cur_ver, ct = _split_packed_mfa_secret(str(raw))
    if cur_ver == cipher.key_version:
        return 1, 0, 1, []
    try:
        plaintext = cipher.decrypt(
            EncryptedCredential(ciphertext=ct, key_version=cur_ver)
        )
        fresh = cipher.encrypt(plaintext)
    except ValueError as exc:
        return (
            1,
            0,
            0,
            [
                {
                    "row_id": str(getattr(row, "id", "")),
                    "field": "mfa_secret_encrypted",
                    "key_version": cur_ver,
                    "error": str(exc)[:120],
                }
            ],
        )
    if not dry_run:
        row.mfa_secret_encrypted = f"{fresh.key_version}:{fresh.ciphertext}"
    return 1, 1, 0, []


async def reencrypt_all_credentials(
    db: AsyncSession,
    *,
    dry_run: bool = False,
    tables: list[str] | None = None,
    cipher: CredentialCipher | None = None,
    mfa_cipher: CredentialCipher | None = None,
) -> dict[str, Any]:
    """扫描并重加密全部（或指定）凭证表中非最新版本的 Fernet 密文。"""
    active_cipher = cipher or build_default_cipher()
    active_mfa_cipher = mfa_cipher or cipher or build_mfa_cipher()
    selected = (
        {t.strip() for t in tables if t and t.strip()}
        if tables
        else set(ALL_CREDENTIAL_TABLES)
    )

    per_table: dict[str, dict[str, Any]] = {}
    total_scanned = 0
    total_rotated = 0
    total_skipped = 0
    total_failed = 0

    for target in _COLUMN_PAIR_TARGETS:
        if target.table_key not in selected:
            continue
        rows = list((await db.execute(select(target.model))).scalars().all())
        t_scanned = t_rotated = t_skipped = 0
        t_failures: list[dict[str, str]] = []
        for row in rows:
            s, r, sk, fails = _reencrypt_row_fields(
                row, target.fields, active_cipher, dry_run=dry_run
            )
            t_scanned += s
            t_rotated += r
            t_skipped += sk
            t_failures.extend(fails)
        per_table[target.table_key] = {
            "scanned": t_scanned,
            "rotated": t_rotated,
            "skipped": t_skipped,
            "failed": len(t_failures),
            "failures": t_failures[:20],
        }
        total_scanned += t_scanned
        total_rotated += t_rotated
        total_skipped += t_skipped
        total_failed += len(t_failures)

    if "user_mfa_secrets" in selected:
        users = list(
            (
                await db.execute(
                    select(User).where(User.mfa_secret_encrypted.is_not(None))
                )
            )
            .scalars()
            .all()
        )
        t_scanned = t_rotated = t_skipped = 0
        t_failures = []
        for u in users:
            s, r, sk, fails = _reencrypt_user_mfa_row(
                u, active_mfa_cipher, dry_run=dry_run
            )
            t_scanned += s
            t_rotated += r
            t_skipped += sk
            t_failures.extend(fails)
        per_table["user_mfa_secrets"] = {
            "scanned": t_scanned,
            "rotated": t_rotated,
            "skipped": t_skipped,
            "failed": len(t_failures),
            "failures": t_failures[:20],
        }
        total_scanned += t_scanned
        total_rotated += t_rotated
        total_skipped += t_skipped
        total_failed += len(t_failures)

    return {
        "active_key_version": active_cipher.key_version,
        "supported_versions": active_cipher.supported_versions(),
        "dry_run": dry_run,
        "total_scanned": total_scanned,
        "total_rotated": total_rotated,
        "total_skipped": total_skipped,
        "total_failed": total_failed,
        "tables": per_table,
    }


async def inspect_keyring_status(
    db: AsyncSession,
    *,
    cipher: CredentialCipher | None = None,
    mfa_cipher: CredentialCipher | None = None,
) -> dict[str, Any]:
    """只读巡检当前密钥环版本及各表尚未迁移到主版本的密文数量。"""
    summary = await reencrypt_all_credentials(
        db, dry_run=True, cipher=cipher, mfa_cipher=mfa_cipher
    )
    return {
        "active_key_version": summary["active_key_version"],
        "supported_versions": summary["supported_versions"],
        "total_credentials": summary["total_scanned"],
        "outdated_credentials": summary["total_rotated"],
        "unreadable_credentials": summary["total_failed"],
        "tables": {
            tbl: {
                "total": info["scanned"],
                "outdated": info["rotated"],
                "up_to_date": info["skipped"],
                "unreadable": info["failed"],
            }
            for tbl, info in summary["tables"].items()
        },
    }
