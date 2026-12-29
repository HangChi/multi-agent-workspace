"""安全加固 #3 单元测试：多版本密钥环全表凭证 Re-encrypt、Dry-Run、幂等性与坏密文隔离。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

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
from app.services.credential_reencrypt_service import (
    inspect_keyring_status,
    reencrypt_all_credentials,
)


class _InMemoryCredentialDB:
    """按 ORM 模型返回内存行集合的轻量假 DB，覆盖全部 9 张凭证表。"""

    def __init__(self, store: dict[Any, list[Any]]) -> None:
        self.store = store

    async def execute(self, stmt: Any) -> Any:
        target_model = None
        for desc in getattr(stmt, "column_descriptions", []):
            entity = desc.get("entity")
            if entity in self.store:
                target_model = entity
                break
        rows = list(self.store.get(target_model, []))
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))


@pytest.mark.asyncio
async def test_reencrypt_dry_run_then_apply_then_idempotent_across_all_tables() -> None:
    old_cipher = CredentialCipher("old-secret-v1-key-material", key_version="v1")
    new_cipher = CredentialCipher.from_settings(
        "old-secret-v1-key-material",
        "v2:new-secret-v2-key-material,v1:old-secret-v1-key-material",
    )
    assert new_cipher.key_version == "v2"
    assert new_cipher.supported_versions() == ["v2", "v1"]

    enc_llm = old_cipher.encrypt("sk-llm-plaintext")
    enc_mcp = old_cipher.encrypt("mcp-token-secret")
    enc_wh = old_cipher.encrypt("whsec-inbound-123")
    enc_im_sign = old_cipher.encrypt("im-signing-secret")
    enc_im_bot = old_cipher.encrypt("im-bot-token")
    enc_a2a = old_cipher.encrypt("a2a-bearer-key")
    enc_git = old_cipher.encrypt("ghp_gitpatsecret")
    enc_kb = old_cipher.encrypt("kb-sync-token")
    enc_openapi = old_cipher.encrypt("openapi-api-key")
    enc_mfa = old_cipher.encrypt("JBSWY3DPEHPK3PXP")
    already_v2 = new_cipher.encrypt("already-rotated-value")

    store: dict[Any, list[Any]] = {
        LlmProvider: [
            SimpleNamespace(
                id="p1",
                api_key_ciphertext=enc_llm.ciphertext,
                key_version=enc_llm.key_version,
            ),
            SimpleNamespace(
                id="p2",
                api_key_ciphertext=already_v2.ciphertext,
                key_version=already_v2.key_version,
            ),
        ],
        ExternalCredential: [
            SimpleNamespace(
                id="ec1",
                ciphertext=enc_mcp.ciphertext,
                key_version=enc_mcp.key_version,
            )
        ],
        InboundWebhook: [
            SimpleNamespace(
                id="wh1",
                secret_ciphertext=enc_wh.ciphertext,
                secret_key_version=enc_wh.key_version,
            )
        ],
        ImBotIntegration: [
            SimpleNamespace(
                id="im1",
                signing_secret_ciphertext=enc_im_sign.ciphertext,
                signing_secret_key_version=enc_im_sign.key_version,
                verification_token_ciphertext=None,
                verification_token_key_version=None,
                bot_token_ciphertext=enc_im_bot.ciphertext,
                bot_token_key_version=enc_im_bot.key_version,
            )
        ],
        ExternalA2AAgent: [
            SimpleNamespace(
                id="a2a1",
                credential_ciphertext=enc_a2a.ciphertext,
                credential_key_version=enc_a2a.key_version,
            )
        ],
        ProjectGitRepo: [
            SimpleNamespace(
                id="git1",
                token_ciphertext=enc_git.ciphertext,
                token_key_version=enc_git.key_version,
            )
        ],
        KnowledgeSyncSource: [
            SimpleNamespace(
                id="kb1",
                auth_token_ciphertext=enc_kb.ciphertext,
                auth_token_key_version=enc_kb.key_version,
            )
        ],
        OpenAPIToolset: [
            SimpleNamespace(
                id="oa1",
                credential_ciphertext=enc_openapi.ciphertext,
                credential_key_version=enc_openapi.key_version,
            )
        ],
        User: [
            SimpleNamespace(
                id="u1",
                mfa_secret_encrypted=f"{enc_mfa.key_version}:{enc_mfa.ciphertext}",
            )
        ],
    }
    db = _InMemoryCredentialDB(store)

    # 1. 只读巡检（dry_run=True）不篡改任何密文
    status = await inspect_keyring_status(db, cipher=new_cipher, mfa_cipher=new_cipher)
    assert status["active_key_version"] == "v2"
    assert status["total_credentials"] == 11
    assert status["outdated_credentials"] == 10
    assert status["unreadable_credentials"] == 0
    assert store[LlmProvider][0].key_version == "v1"

    # 2. 执行全库重加密（dry_run=False）
    summary = await reencrypt_all_credentials(
        db, dry_run=False, cipher=new_cipher, mfa_cipher=new_cipher
    )
    assert summary["total_scanned"] == 11
    assert summary["total_rotated"] == 10
    assert summary["total_skipped"] == 1
    assert summary["total_failed"] == 0

    # 3. 摘除旧密钥 v1，仅凭新密钥 v2 即可解密全部 10 条迁移后的凭证
    v2_only_cipher = CredentialCipher("new-secret-v2-key-material", key_version="v2")
    assert (
        v2_only_cipher.decrypt(
            EncryptedCredential(
                store[LlmProvider][0].api_key_ciphertext,
                store[LlmProvider][0].key_version,
            )
        )
        == "sk-llm-plaintext"
    )
    assert (
        v2_only_cipher.decrypt(
            EncryptedCredential(
                store[ImBotIntegration][0].bot_token_ciphertext,
                store[ImBotIntegration][0].bot_token_key_version,
            )
        )
        == "im-bot-token"
    )
    mfa_ver, _, mfa_ct = store[User][0].mfa_secret_encrypted.partition(":")
    assert mfa_ver == "v2"
    assert (
        v2_only_cipher.decrypt(EncryptedCredential(mfa_ct, mfa_ver))
        == "JBSWY3DPEHPK3PXP"
    )

    # 4. 再次运行完全幂等（0 条需要轮换）
    second = await reencrypt_all_credentials(
        db, dry_run=False, cipher=v2_only_cipher, mfa_cipher=v2_only_cipher
    )
    assert second["total_rotated"] == 0
    assert second["total_skipped"] == 11


@pytest.mark.asyncio
async def test_reencrypt_isolates_corrupted_or_unknown_version_records() -> None:
    old_cipher = CredentialCipher("old-secret-v1-key-material", key_version="v1")
    new_cipher = CredentialCipher.from_settings(
        "old-secret-v1-key-material",
        "v2:new-secret-v2-key-material,v1:old-secret-v1-key-material",
    )
    good = old_cipher.encrypt("good-token")
    store: dict[Any, list[Any]] = {
        LlmProvider: [
            SimpleNamespace(
                id="bad-ver",
                api_key_ciphertext="not-decryptable",
                key_version="v0-retired",
            ),
            SimpleNamespace(
                id="good-row",
                api_key_ciphertext=good.ciphertext,
                key_version=good.key_version,
            ),
        ]
    }
    db = _InMemoryCredentialDB(store)

    res = await reencrypt_all_credentials(
        db, dry_run=False, tables=["llm_providers"], cipher=new_cipher
    )
    assert res["total_scanned"] == 2
    assert res["total_rotated"] == 1
    assert res["total_failed"] == 1
    assert res["tables"]["llm_providers"]["failures"][0]["row_id"] == "bad-ver"
    assert store[LlmProvider][1].key_version == "v2"


@pytest.mark.asyncio
async def test_admin_credentials_endpoints_status_reencrypt_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from app.api.errors import AppError
    from app.api.v1 import admin_credentials as ac_mod

    admin = SimpleNamespace(id="admin-1", role="admin")
    fake_db = SimpleNamespace(commit=AsyncMock())

    monkeypatch.setattr(
        ac_mod.credential_reencrypt_service,
        "inspect_keyring_status",
        AsyncMock(
            return_value={
                "active_key_version": "v2",
                "supported_versions": ["v2", "v1"],
                "total_credentials": 3,
                "outdated_credentials": 2,
                "unreadable_credentials": 0,
                "tables": {},
            }
        ),
    )
    status = await ac_mod.get_keyring_status(admin, fake_db)
    assert status["active_key_version"] == "v2"
    assert status["outdated_credentials"] == 2

    # 未知表名触发 INVALID_INPUT
    with pytest.raises(AppError) as exc_info:
        await ac_mod.reencrypt_credentials(
            ac_mod.ReencryptCredentialsIn(dry_run=True, tables=["nonexistent_table"]),
            admin,
            fake_db,
        )
    assert exc_info.value.code == "INVALID_INPUT"

    # 合法请求调用重加密服务 + 写严格审计 + commit
    audit_calls: list[dict[str, Any]] = []

    async def _fake_audit(_db: Any, **kwargs: Any) -> None:
        audit_calls.append(kwargs)

    monkeypatch.setattr(ac_mod, "write_audit", _fake_audit)
    monkeypatch.setattr(
        ac_mod.credential_reencrypt_service,
        "reencrypt_all_credentials",
        AsyncMock(
            return_value={
                "active_key_version": "v2",
                "supported_versions": ["v2", "v1"],
                "dry_run": False,
                "total_scanned": 2,
                "total_rotated": 2,
                "total_skipped": 0,
                "total_failed": 0,
                "tables": {
                    "llm_providers": {
                        "scanned": 2,
                        "rotated": 2,
                        "skipped": 0,
                        "failed": 0,
                        "failures": [],
                    }
                },
            }
        ),
    )
    res = await ac_mod.reencrypt_credentials(
        ac_mod.ReencryptCredentialsIn(dry_run=False, tables=["llm_providers"]),
        admin,
        fake_db,
    )
    assert res["total_rotated"] == 2
    assert len(audit_calls) == 1
    assert audit_calls[0]["action"] == "admin_credentials_reencrypt"
    assert audit_calls[0]["strict"] is True
    fake_db.commit.assert_awaited_once()
