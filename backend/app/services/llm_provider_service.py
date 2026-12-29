"""多模型供应商管理、连通性探针与动态健康路由服务（034 #10）。"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.config import settings
from app.core.net_guard import (
    NetGuardError,
    is_metadata_address,
    normalize_http_url,
    pinned_http_request,
    resolve_hosts,
)
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.models.llm_provider import LlmProvider
from app.schemas.llm_provider import LlmProviderCreate, LlmProviderUpdate

_PROBE_TIMEOUT_S = 8.0
_MAX_PROBE_RESPONSE_BYTES = 262_144

PRESET_MODELS: tuple[str, ...] = (
    "Deepseek-V4.1-Flash",
    "DeepSeek-V4-Pro-0813",
    "GLM-5.3",
    "Kimi-K3",
    "qwen-flash",
    "doubao-seed-2.0-pro",
)


def _cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def mask_api_key(raw: str) -> str:
    """将 API Key 脱敏为前缀 + 末 4 位（绝不回显中间明文）。"""
    trimmed = raw.strip()
    if len(trimmed) <= 6:
        return "****"
    prefix = "sk-" if trimmed.startswith("sk-") else trimmed[:2]
    return f"{prefix}****{trimmed[-4:]}"


def encrypt_api_key(raw: str) -> EncryptedCredential:
    return _cipher().encrypt(raw.strip())


def decrypt_api_key(ciphertext: str, key_version: str = "v1") -> str:
    return _cipher().decrypt(
        EncryptedCredential(ciphertext=ciphertext, key_version=key_version)
    )


async def _resolve_provider_addresses(url: str) -> tuple[list[str], str | None]:
    """解析供应商网关 IP 并拦截云元数据地址，返回可直连 IP 列表防 DNS Rebinding（S-03）。"""
    host = urlparse(url).hostname or ""
    if not host:
        return [], "缺少有效主机名"
    try:
        ips = await resolve_hosts(host)
    except NetGuardError as exc:
        return [], str(exc)
    if any(is_metadata_address(ip) for ip in ips):
        return [], "禁止指向云元数据地址"
    return ips, None


async def _target_url_error(url: str) -> str | None:
    """拦截云元数据地址（169.254.169.254 等）；允许公网与企业自建内网推理网关。"""
    _ips, err = await _resolve_provider_addresses(url)
    return err


async def validate_provider_base_url(raw_url: str) -> str:
    try:
        normalized = normalize_http_url(raw_url).rstrip("/")
    except NetGuardError as exc:
        raise AppError("INVALID_INPUT", f"供应商地址不合法：{exc}") from exc
    err = await _target_url_error(normalized)
    if err:
        raise AppError("INVALID_INPUT", f"供应商地址不允许使用：{err}")
    return normalized


def select_providers_from_list(
    providers: Sequence[LlmProvider], model: str
) -> list[LlmProvider]:
    """返回指定模型的全部候选启用供应商（按健康优先、priority 升序排列），用于运行时 Failover。"""
    enabled = [p for p in providers if p.enabled]
    if not enabled:
        return []

    clean_target = (model or "").split("/", 1)[-1].strip().lower()
    matched: list[LlmProvider] = []
    for p in enabled:
        declared = {
            str(m).split("/", 1)[-1].strip().lower()
            for m in (p.models or [])
            if str(m).strip()
        }
        if clean_target and clean_target in declared:
            matched.append(p)

    def _sort_key(p: LlmProvider) -> tuple[int, int, str]:
        unhealthy_penalty = 1 if p.last_probe_status == "unhealthy" else 0
        return (unhealthy_penalty, int(p.priority or 100), p.name or "")

    ordered: list[LlmProvider] = []
    seen_ids: set[str] = set()
    if matched:
        matched.sort(key=_sort_key)
        for item in matched:
            ordered.append(item)
            seen_ids.add(item.id)

    defaults = [p for p in enabled if p.is_default and p.id not in seen_ids]
    if defaults:
        defaults.sort(key=_sort_key)
        ordered.extend(defaults)
    return ordered


def select_provider_from_list(
    providers: Sequence[LlmProvider], model: str
) -> LlmProvider | None:
    """按模型精确/不区分大小写匹配启用供应商，健康（非 unhealthy）与 priority 数字小者优先；未命中回退默认供应商。"""
    candidates = select_providers_from_list(providers, model)
    return candidates[0] if candidates else None


def _provider_custom_price(provider: LlmProvider) -> tuple[float, float] | None:
    in_p = getattr(provider, "input_price_usd_per_1k", None)
    out_p = getattr(provider, "output_price_usd_per_1k", None)
    if in_p is not None and out_p is not None:
        return (float(in_p), float(out_p))
    return None


def parse_fallback_models_spec(spec: str, primary_model: str) -> list[str]:
    """解析跨模型降级配置，返回按优先级排序且去重的降级模型列表（自动剔除主模型自身）。

    支持三种格式：
    1. JSON 对象：`{"DeepSeek-V4-Pro": ["Deepseek-V4.1-Flash", "qwen-flash"], "*": ["qwen-flash"]}`
    2. 映射短语法：`DeepSeek-V4-Pro:Deepseek-V4.1-Flash|qwen-flash, *:qwen-flash`
    3. 全局降级列表：`Deepseek-V4.1-Flash,qwen-flash`
    """
    raw = (spec or "").strip()
    if not raw:
        return []
    primary_clean = (primary_model or "").strip()
    primary_low = primary_clean.lower()
    primary_short = primary_low.split("/", 1)[-1]

    candidates: list[str] = []
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            normalized_map = {
                str(k).strip().lower(): v for k, v in parsed.items() if str(k).strip()
            }
            matched = (
                normalized_map.get(primary_low)
                or normalized_map.get(primary_short)
                or normalized_map.get("*")
            )
            if isinstance(matched, str):
                candidates.extend(
                    part.strip() for part in matched.replace("|", ",").split(",")
                )
            elif isinstance(matched, list):
                candidates.extend(str(item).strip() for item in matched)
    elif ":" in raw:
        mapping: dict[str, list[str]] = {}
        for entry in raw.split(","):
            item = entry.strip()
            if not item or ":" not in item:
                continue
            src, _, targets = item.partition(":")
            src_key = src.strip().lower()
            target_list = [t.strip() for t in targets.split("|") if t.strip()]
            if src_key and target_list:
                mapping[src_key] = target_list
        candidates.extend(
            mapping.get(primary_low)
            or mapping.get(primary_short)
            or mapping.get("*")
            or []
        )
    else:
        candidates.extend(part.strip() for part in raw.split(",") if part.strip())

    seen: set[str] = {primary_low, primary_short}
    result: list[str] = []
    for name in candidates:
        if not name:
            continue
        low = name.lower()
        short = low.split("/", 1)[-1]
        if low in seen or short in seen:
            continue
        seen.add(low)
        seen.add(short)
        result.append(name)
    return result


async def resolve_llm_candidates(
    db: AsyncSession | Any,
    model: str,
    *,
    fallback_models_spec: str | None = None,
) -> list[dict[str, Any]]:
    """返回有序多模型供应商候选列表（含同模型多供应商 Failover + 跨模型自动降级）。"""
    spec = (
        settings.llm_fallback_models
        if fallback_models_spec is None
        else fallback_models_spec
    )
    fallback_models = parse_fallback_models_spec(spec, model)

    execute_fn = getattr(db, "execute", None)
    rows: list[LlmProvider] = []
    if callable(execute_fn):
        try:
            res = await execute_fn(
                select(LlmProvider)
                .where(LlmProvider.enabled.is_(True))
                .order_by(LlmProvider.priority.asc(), LlmProvider.created_at.asc())
            )
            scalars_fn = getattr(res, "scalars", None)
            if callable(scalars_fn):
                rows = list(scalars_fn().all())
        except Exception:  # noqa: BLE001 - 轻量单测假 DB 不含 llm_providers 时平滑回退全局配置
            rows = []

    if not rows:
        return []

    candidates: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for target_model in [model, *fallback_models]:
        ordered = select_providers_from_list(rows, target_model)
        for chosen in ordered:
            pair_key = (chosen.id, target_model.strip().lower())
            if pair_key in seen_pairs:
                continue
            try:
                api_key = decrypt_api_key(chosen.api_key_ciphertext, chosen.key_version)
            except ValueError:
                continue
            seen_pairs.add(pair_key)
            candidates.append(
                {
                    "provider_id": chosen.id,
                    "base_url": chosen.base_url,
                    "api_key": api_key,
                    "model": target_model,
                    "custom_price_usd_per_1k": _provider_custom_price(chosen),
                }
            )
    return candidates


async def record_provider_runtime_health(
    db: AsyncSession,
    provider_id: str,
    *,
    healthy: bool,
    error: str | None = None,
) -> None:
    """运行期调用结果回写供应商健康态，支持自动降级故障网关与自动恢复。"""
    provider = await db.get(LlmProvider, provider_id)
    if provider is None:
        return
    new_status = "healthy" if healthy else "unhealthy"
    if provider.last_probe_status == new_status and (
        healthy or provider.last_probe_error == (error or "")[:500]
    ):
        return
    provider.last_probe_status = new_status
    provider.last_probe_error = None if healthy else (error or "")[:500]
    provider.last_probed_at = datetime.now(UTC)
    await db.commit()


async def probe_all_enabled_providers(db: AsyncSession) -> dict[str, int]:
    """周期探活全部启用的模型供应商，及时发现宕机网关并恢复已自愈网关。"""
    providers = list(
        (
            await db.execute(
                select(LlmProvider)
                .where(LlmProvider.enabled.is_(True))
                .order_by(LlmProvider.priority.asc())
            )
        )
        .scalars()
        .all()
    )
    summary = {"total": len(providers), "healthy": 0, "unhealthy": 0}
    for provider in providers:
        result = await probe_provider_instance(provider)
        if result["ok"]:
            summary["healthy"] += 1
        else:
            summary["unhealthy"] += 1
    if providers:
        await db.commit()
    return summary


async def resolve_llm_credentials(
    db: AsyncSession | Any, model: str
) -> tuple[str | None, str | None]:
    """为指定模型解析动态供应商 `(base_url, api_key)`；无配置或测试桩环境回退 `(None, None)` 使用全局 env。"""
    execute_fn = getattr(db, "execute", None)
    if not callable(execute_fn):
        return None, None
    try:
        res = await execute_fn(
            select(LlmProvider)
            .where(LlmProvider.enabled.is_(True))
            .order_by(LlmProvider.priority.asc(), LlmProvider.created_at.asc())
        )
        scalars_fn = getattr(res, "scalars", None)
        if not callable(scalars_fn):
            return None, None
        rows = list(scalars_fn().all())
    except Exception:  # noqa: BLE001 - 轻量单测假 DB 不含 llm_providers 时平滑回退全局配置
        return None, None

    chosen = select_provider_from_list(rows, model)
    if chosen is None:
        return None, None
    try:
        api_key = decrypt_api_key(chosen.api_key_ciphertext, chosen.key_version)
    except ValueError:
        return None, None
    return chosen.base_url, api_key


async def list_providers(db: AsyncSession) -> list[LlmProvider]:
    return list(
        (
            await db.execute(
                select(LlmProvider).order_by(
                    LlmProvider.priority.asc(), LlmProvider.created_at.asc()
                )
            )
        )
        .scalars()
        .all()
    )


async def _ensure_name_unique(
    db: AsyncSession, name: str, *, exclude_id: str | None = None
) -> None:
    stmt = select(LlmProvider.id).where(LlmProvider.name == name)
    if exclude_id:
        stmt = stmt.where(LlmProvider.id != exclude_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise AppError("CONFLICT", f"模型供应商「{name}」已存在")


async def create_provider(
    db: AsyncSession, *, user_id: str, payload: LlmProviderCreate
) -> LlmProvider:
    await _ensure_name_unique(db, payload.name)
    base_url = await validate_provider_base_url(payload.base_url)
    encrypted = encrypt_api_key(payload.api_key)
    if payload.is_default:
        await db.execute(update(LlmProvider).values(is_default=False))
    provider = LlmProvider(
        name=payload.name,
        base_url=base_url,
        api_key_ciphertext=encrypted.ciphertext,
        key_version=encrypted.key_version,
        api_key_masked=mask_api_key(payload.api_key),
        models=payload.models,
        is_default=payload.is_default,
        enabled=payload.enabled,
        priority=payload.priority,
        input_price_usd_per_1k=payload.input_price_usd_per_1k,
        output_price_usd_per_1k=payload.output_price_usd_per_1k,
        created_by=user_id,
    )
    db.add(provider)
    await db.flush()
    return provider


async def update_provider(
    db: AsyncSession, *, provider_id: str, payload: LlmProviderUpdate
) -> LlmProvider:
    provider = await db.get(LlmProvider, provider_id)
    if provider is None:
        raise_for_missing("llm_provider")
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("name"):
        await _ensure_name_unique(db, changes["name"], exclude_id=provider.id)
        provider.name = changes["name"]
    if changes.get("base_url"):
        provider.base_url = await validate_provider_base_url(changes["base_url"])
    if changes.get("api_key"):
        encrypted = encrypt_api_key(changes["api_key"])
        provider.api_key_ciphertext = encrypted.ciphertext
        provider.key_version = encrypted.key_version
        provider.api_key_masked = mask_api_key(changes["api_key"])
    if "models" in changes and changes["models"] is not None:
        provider.models = changes["models"]
    if "enabled" in changes and changes["enabled"] is not None:
        provider.enabled = bool(changes["enabled"])
    if "priority" in changes and changes["priority"] is not None:
        provider.priority = int(changes["priority"])
    if "input_price_usd_per_1k" in changes:
        provider.input_price_usd_per_1k = changes["input_price_usd_per_1k"]
    if "output_price_usd_per_1k" in changes:
        provider.output_price_usd_per_1k = changes["output_price_usd_per_1k"]
    if "is_default" in changes and changes["is_default"] is not None:
        if changes["is_default"]:
            await db.execute(
                update(LlmProvider)
                .where(LlmProvider.id != provider.id)
                .values(is_default=False)
            )
        provider.is_default = bool(changes["is_default"])
    await db.flush()
    return provider


async def delete_provider(db: AsyncSession, *, provider_id: str) -> LlmProvider:
    provider = await db.get(LlmProvider, provider_id)
    if provider is None:
        raise_for_missing("llm_provider")
    await db.delete(provider)
    await db.flush()
    return provider


async def probe_provider_instance(
    provider: LlmProvider, *, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:
    """对单个供应商实例执行连通性探针（优先 GET /models，404/405 时回退 1-token chat/completions）。"""
    pinned_addrs: list[str] = []
    if client is None:
        pinned_addrs, err = await _resolve_provider_addresses(provider.base_url)
    else:
        err = await _target_url_error(provider.base_url)
    now = datetime.now(UTC)
    if err:
        provider.last_probe_status = "unhealthy"
        provider.last_probe_latency_ms = None
        provider.last_probe_error = f"地址安全校验拒绝：{err}"[:500]
        provider.last_probed_at = now
        return {
            "ok": False,
            "status": "unhealthy",
            "latency_ms": None,
            "discovered_models": [],
            "error": provider.last_probe_error,
        }

    try:
        api_key = decrypt_api_key(provider.api_key_ciphertext, provider.key_version)
    except ValueError:
        provider.last_probe_status = "unhealthy"
        provider.last_probe_error = "供应商密钥解密失败，请重新写入 API Key"
        provider.last_probed_at = now
        return {
            "ok": False,
            "status": "unhealthy",
            "latency_ms": None,
            "discovered_models": [],
            "error": provider.last_probe_error,
        }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "AgentWorkbench-LLMProbe/1.0",
    }
    base = provider.base_url.rstrip("/")

    started = time.monotonic()
    discovered: list[str] = []
    probe_error: str | None = None
    ok = False
    try:
        resp = await pinned_http_request(
            "GET",
            f"{base}/models",
            addresses=pinned_addrs,
            client=client,
            headers=headers,
            timeout=_PROBE_TIMEOUT_S,
            max_bytes=_MAX_PROBE_RESPONSE_BYTES,
        )
        if resp.status_code in {404, 405} and provider.models:
            # 部分兼容网关未暴露 /models，回退对首个声明模型发 1-token 最小探针
            resp = await pinned_http_request(
                "POST",
                f"{base}/chat/completions",
                addresses=pinned_addrs,
                client=client,
                headers=headers,
                json_body={
                    "model": provider.models[0],
                    "messages": [{"role": "user", "content": "ping"}],
                    "max_tokens": 1,
                },
                timeout=_PROBE_TIMEOUT_S,
                max_bytes=_MAX_PROBE_RESPONSE_BYTES,
            )
        if 200 <= resp.status_code < 300:
            ok = True
            try:
                payload = json.loads(resp.content)
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    discovered = [
                        str(item["id"])
                        for item in payload["data"]
                        if isinstance(item, dict) and item.get("id")
                    ][:50]
            except (ValueError, json.JSONDecodeError):
                discovered = []
        else:
            probe_error = f"HTTP {resp.status_code}"
    except httpx.TimeoutException:
        probe_error = "连通性探针请求超时（8s）"
    except httpx.HTTPError as exc:
        probe_error = f"{type(exc).__name__}: {exc}"[:200]

    latency_ms = int((time.monotonic() - started) * 1000)
    provider.last_probe_status = "healthy" if ok else "unhealthy"
    provider.last_probe_latency_ms = latency_ms
    provider.last_probe_error = None if ok else (probe_error or "探针失败")[:500]
    provider.last_probed_at = now
    return {
        "ok": ok,
        "status": provider.last_probe_status,
        "latency_ms": latency_ms,
        "discovered_models": discovered,
        "error": provider.last_probe_error,
    }


async def probe_provider(db: AsyncSession, *, provider_id: str) -> dict[str, Any]:
    provider = await db.get(LlmProvider, provider_id)
    if provider is None:
        raise_for_missing("llm_provider")
    result = await probe_provider_instance(provider)
    await db.flush()
    return result


async def list_available_models(db: AsyncSession) -> list[dict[str, Any]]:
    """返回启用供应商声明的模型 + 系统预设模型去重合并清单（供 Agent 表单下拉选择）。"""
    providers = [p for p in await list_providers(db) if p.enabled]
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for p in providers:
        healthy = p.last_probe_status != "unhealthy"
        for m in p.models or []:
            name = str(m).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            items.append({"model": name, "provider_name": p.name, "healthy": healthy})
    for preset in PRESET_MODELS:
        if preset not in seen:
            seen.add(preset)
            items.append({"model": preset, "provider_name": None, "healthy": True})
    return items
