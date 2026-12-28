"""外部 A2A（Agent-to-Agent）智能体注册、发现与调用服务（044）。

安全契约：
- 所有外部 A2A URL 统一经 `net_guard` SSRF 校验（禁止云元数据，默认拦截私网）；
- 外部认证凭证经 Fernet 多版本密钥环加密落库，仅在发起出站请求边界解密。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.config import settings
from app.core.net_guard import (
    NetGuardError,
    pinned_http_request,
    validate_and_pin_url,
)
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.models.open_ecosystem import ExternalA2AAgent
from app.schemas.open_ecosystem import ExternalA2AAgentCreate, ExternalA2AAgentUpdate

logger = structlog.get_logger(__name__)


def _cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def _url_origin(raw_url: str) -> tuple[str, str, int]:
    parsed = urlparse(raw_url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


async def validate_and_pin_a2a_url(raw_url: str) -> tuple[str, list[str]]:
    """校验外部 A2A URL 合法性与 SSRF 边界，返回 `(规范化 URL, 可直连 IP 列表)`。"""
    try:
        url, addrs = await validate_and_pin_url(
            raw_url, allow_private_hosts=settings.notification_allow_private_hosts
        )
    except NetGuardError as exc:
        raise AppError("INVALID_INPUT", f"外部 A2A 地址安全校验未通过：{exc}") from None
    return url.rstrip("/"), addrs


async def validate_a2a_url(raw_url: str) -> str:
    """校验外部 A2A URL 合法性与 SSRF 边界，返回规范化 URL（去掉末尾斜杠）。"""
    url, _ = await validate_and_pin_a2a_url(raw_url)
    return url


def _build_auth_headers(agent: ExternalA2AAgent) -> dict[str, str]:
    if agent.auth_type == "none" or not agent.credential_ciphertext:
        return {}
    secret = _cipher().decrypt(
        EncryptedCredential(
            ciphertext=agent.credential_ciphertext,
            key_version=agent.credential_key_version or "v1",
        )
    )
    if agent.auth_type == "bearer":
        return {"Authorization": f"Bearer {secret}"}
    header_name = (agent.auth_header or "X-API-Key").strip() or "X-API-Key"
    return {header_name: secret}


async def list_external_agents(
    db: AsyncSession, *, owner_id: str, enabled_only: bool = False
) -> list[ExternalA2AAgent]:
    stmt = select(ExternalA2AAgent).where(ExternalA2AAgent.owner_id == owner_id)
    if enabled_only:
        stmt = stmt.where(ExternalA2AAgent.enabled.is_(True))
    stmt = stmt.order_by(ExternalA2AAgent.created_at.desc(), ExternalA2AAgent.id.desc())
    return list((await db.execute(stmt)).scalars().all())


async def get_owned_external_agent(
    db: AsyncSession, *, agent_id: str, owner_id: str
) -> ExternalA2AAgent:
    row = await db.get(ExternalA2AAgent, agent_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("external_a2a_agent")
    return row


async def create_external_agent(
    db: AsyncSession, *, owner_id: str, payload: ExternalA2AAgentCreate
) -> ExternalA2AAgent:
    url = await validate_a2a_url(payload.base_url)
    dup = (
        await db.execute(
            select(ExternalA2AAgent).where(
                ExternalA2AAgent.owner_id == owner_id,
                ExternalA2AAgent.name == payload.name.strip(),
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError("CONFLICT", f"外部 A2A Agent「{payload.name}」已存在")

    ct: str | None = None
    ver: str | None = None
    if payload.credential and payload.credential.strip():
        enc = _cipher().encrypt(payload.credential.strip())
        ct, ver = enc.ciphertext, enc.key_version

    row = ExternalA2AAgent(
        owner_id=owner_id,
        name=payload.name.strip(),
        base_url=url,
        description=(payload.description or "").strip() or None,
        auth_type=payload.auth_type,
        auth_header=(payload.auth_header or "").strip() or None,
        credential_ciphertext=ct,
        credential_key_version=ver,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    return row


async def update_external_agent(
    db: AsyncSession,
    *,
    agent_id: str,
    owner_id: str,
    payload: ExternalA2AAgentUpdate,
) -> ExternalA2AAgent:
    row = await get_owned_external_agent(db, agent_id=agent_id, owner_id=owner_id)
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.base_url is not None:
        row.base_url = await validate_a2a_url(payload.base_url)
    if payload.description is not None:
        row.description = payload.description.strip() or None
    if payload.auth_type is not None:
        row.auth_type = payload.auth_type
    if payload.auth_header is not None:
        row.auth_header = payload.auth_header.strip() or None
    if payload.credential is not None:
        if payload.credential.strip():
            enc = _cipher().encrypt(payload.credential.strip())
            row.credential_ciphertext = enc.ciphertext
            row.credential_key_version = enc.key_version
        else:
            row.credential_ciphertext = None
            row.credential_key_version = None
    if payload.enabled is not None:
        row.enabled = payload.enabled
    await db.flush()
    return row


async def delete_external_agent(
    db: AsyncSession, *, agent_id: str, owner_id: str
) -> None:
    row = await get_owned_external_agent(db, agent_id=agent_id, owner_id=owner_id)
    await db.delete(row)
    await db.flush()


async def discover_external_agent_card(
    db: AsyncSession,
    *,
    agent_id: str,
    owner_id: str,
    http_client: httpx.AsyncClient | None = None,
) -> ExternalA2AAgent:
    """探测外部 A2A Agent 的 `.well-known/agent.json` 并刷新本地缓存。"""
    row = await get_owned_external_agent(db, agent_id=agent_id, owner_id=owner_id)
    card_url = (
        row.base_url
        if row.base_url.endswith("/.well-known/agent.json")
        else f"{row.base_url}/.well-known/agent.json"
    )
    pinned_addrs: list[str] | None = None
    if http_client is not None:
        await validate_a2a_url(card_url)
    else:
        card_url, pinned_addrs = await validate_and_pin_a2a_url(card_url)

    headers = {"Accept": "application/json", **_build_auth_headers(row)}
    try:
        resp = await pinned_http_request(
            "GET",
            card_url,
            addresses=pinned_addrs,
            client=http_client,
            headers=headers,
            timeout=10.0,
            max_bytes=262_144,
        )
        if resp.status_code >= 400:
            raise AppError(
                "BAD_GATEWAY", f"外部 Agent Card 探测失败（HTTP {resp.status_code}）"
            )
        card = json.loads(resp.content.decode("utf-8"))
        if not isinstance(card, dict) or not card.get("name"):
            raise AppError("BAD_GATEWAY", "远端返回的不是合法 A2A Agent Card")
        if card.get("url") and _url_origin(str(card["url"])) != _url_origin(
            row.base_url
        ):
            raise AppError(
                "INVALID_INPUT",
                "外部 Agent Card 声明的 RPC 地址与注册域名不一致，已拒绝保存",
            )
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AppError("BAD_GATEWAY", f"无法连接外部 A2A Agent：{exc}") from None

    row.card_json = card
    if not row.description and isinstance(card.get("description"), str):
        row.description = card["description"][:1000]
    row.last_discovered_at = datetime.now(UTC)
    await db.flush()
    return row


async def invoke_external_a2a(
    agent: ExternalA2AAgent,
    *,
    message: str,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """向外部 A2A Agent 发送 JSON-RPC 2.0 `tasks/send` 请求并提取结果文本。"""
    rpc_url = (
        str(agent.card_json.get("url"))
        if isinstance(agent.card_json, dict) and agent.card_json.get("url")
        else f"{agent.base_url}/rpc"
    )
    if _url_origin(rpc_url) != _url_origin(agent.base_url):
        raise AppError(
            "INVALID_INPUT", "外部 A2A RPC 地址与注册源域名不一致，已阻断请求"
        )
    pinned_addrs: list[str] | None = None
    if http_client is not None:
        await validate_a2a_url(rpc_url)
    else:
        rpc_url, pinned_addrs = await validate_and_pin_a2a_url(rpc_url)

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        **_build_auth_headers(agent),
    }
    body = {
        "jsonrpc": "2.0",
        "id": str(uuid.uuid4()),
        "method": "tasks/send",
        "params": {
            "id": str(uuid.uuid4()),
            "message": {
                "role": "user",
                "parts": [{"type": "text", "text": message}],
            },
        },
    }

    resp = await pinned_http_request(
        "POST",
        rpc_url,
        addresses=pinned_addrs,
        client=http_client,
        headers=headers,
        json_body=body,
        timeout=30.0,
        max_bytes=524_288,
    )
    if resp.status_code >= 400:
        raise AppError("BAD_GATEWAY", f"外部 A2A 调用失败（HTTP {resp.status_code}）")
    try:
        parsed = json.loads(resp.content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = {"raw": resp.content.decode("utf-8", errors="replace")}
    rpc_resp: dict[str, Any] = parsed if isinstance(parsed, dict) else {"raw": parsed}

    if isinstance(rpc_resp.get("error"), dict):
        err_msg = rpc_resp["error"].get("message") or "A2A RPC error"
        return {"ok": False, "error": str(err_msg), "raw": rpc_resp}

    result_raw = rpc_resp.get("result")
    result: dict[str, Any] = result_raw if isinstance(result_raw, dict) else {}
    texts: list[str] = []
    for artifact in result.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        for part in artifact.get("parts") or []:
            if isinstance(part, dict) and part.get("text"):
                texts.append(str(part["text"]))
    status_obj = result.get("status")
    state = status_obj.get("state") if isinstance(status_obj, dict) else "unknown"
    return {
        "ok": True,
        "task_id": result.get("id"),
        "state": state,
        "output": "\n".join(texts).strip() or str(result)[:2000],
    }
