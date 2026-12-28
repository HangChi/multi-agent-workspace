"""声明式 OpenAPI 3.x / Swagger 2.0 一键导工具服务（046）。

安全契约：
- 仅支持安全 `yaml.safe_load` / `json.loads` 解析；
- `base_url` 统一经 `net_guard` SSRF 校验（禁止云元数据，默认拦内网）；
- 认证凭证经 Fernet 多版本密钥环加密落库，仅在出站请求瞬间解密。
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import yaml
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
from app.models.skills_and_openapi import OpenAPIToolset
from app.schemas.skills_and_openapi import (
    OpenAPIToolsetCreate,
    OpenAPIToolsetUpdate,
)

_HTTP_METHODS = ("get", "post", "put", "patch", "delete")
_MAX_OPERATIONS = 50
_MAX_RESPONSE_CHARS = 32_000
_NON_IDENT_RE = re.compile(r"[^a-zA-Z0-9_]+")
_PATH_PARAM_RE = re.compile(r"\{([^}]+)\}")
_FORBIDDEN_CALLER_HEADERS = frozenset(
    {
        "host",
        "authorization",
        "proxy-authorization",
        "cookie",
        "content-length",
        "transfer-encoding",
        "connection",
    }
)


def _cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def _slugify(raw: str, max_len: int = 48) -> str:
    s = _NON_IDENT_RE.sub("_", (raw or "").strip().lower()).strip("_")
    return (s or "api")[:max_len]


def parse_openapi_document(raw_spec: str) -> dict[str, Any]:
    """解析 JSON 或 YAML 格式的 OpenAPI 3.x / Swagger 2.0 文档。"""
    text = (raw_spec or "").strip()
    if not text:
        raise AppError("INVALID_INPUT", "OpenAPI 规范内容不能为空")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise AppError(
                "INVALID_INPUT", f"OpenAPI YAML/JSON 解析失败：{exc}"
            ) from None

    if not isinstance(doc, dict):
        raise AppError("INVALID_INPUT", "OpenAPI 规范顶层必须是对象")
    if not (doc.get("openapi") or doc.get("swagger")):
        raise AppError(
            "INVALID_INPUT",
            "缺少 openapi 或 swagger 版本字段，请提供合法 OpenAPI 3.x / Swagger 2.0 文档",
        )
    if not isinstance(doc.get("paths"), dict) or not doc["paths"]:
        raise AppError("INVALID_INPUT", "OpenAPI 规范中未定义任何 paths 接口")
    return doc


def extract_base_url(doc: dict[str, Any], override: str | None = None) -> str:
    if override and override.strip():
        return override.strip()
    # OpenAPI 3.x
    servers = doc.get("servers")
    if isinstance(servers, list) and servers:
        first = servers[0]
        if (
            isinstance(first, dict)
            and isinstance(first.get("url"), str)
            and first["url"].strip()
        ):
            return first["url"].strip()
    # Swagger 2.0
    host = str(doc.get("host") or "").strip()
    if host:
        schemes = doc.get("schemes")
        scheme = str(schemes[0]) if isinstance(schemes, list) and schemes else "https"
        base_path = str(doc.get("basePath") or "").strip()
        return f"{scheme}://{host}{base_path}"
    raise AppError(
        "INVALID_INPUT", "无法从规范提取 servers/host，请填写 base_url_override"
    )


async def validate_and_pin_openapi_url(raw_url: str) -> tuple[str, list[str]]:
    try:
        url, addrs = await validate_and_pin_url(
            raw_url, allow_private_hosts=settings.notification_allow_private_hosts
        )
    except NetGuardError as exc:
        raise AppError(
            "INVALID_INPUT", f"OpenAPI 服务地址安全校验未通过：{exc}"
        ) from None
    return url.rstrip("/"), addrs


async def validate_openapi_url(raw_url: str) -> str:
    url, _ = await validate_and_pin_openapi_url(raw_url)
    return url


def extract_operations(
    doc: dict[str, Any], *, toolset_slug: str
) -> list[dict[str, Any]]:
    """从 OpenAPI `paths` 提取可调用操作定义与参数 schema。"""
    paths = doc.get("paths") or {}
    ops: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        raw_path_params = path_item.get("parameters")
        path_level_params: list[Any] = (
            raw_path_params if isinstance(raw_path_params, list) else []
        )
        for method in _HTTP_METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            raw_op_id = str(op.get("operationId") or f"{method}_{_slugify(path, 36)}")
            op_id = _slugify(raw_op_id, 40)
            while op_id in used_ids:
                op_id = f"{op_id}_{len(used_ids)}"
            used_ids.add(op_id)

            merged_params = [
                p
                for p in [*path_level_params, *(op.get("parameters") or [])]
                if isinstance(p, dict) and p.get("name")
            ]
            params_out: list[dict[str, Any]] = []
            body_schema: dict[str, Any] | None = None

            for p in merged_params:
                loc = str(p.get("in") or "query")
                if loc == "body" and isinstance(p.get("schema"), dict):
                    body_schema = p["schema"]
                    continue
                if loc not in {"path", "query", "header"}:
                    continue
                raw_p_schema = p.get("schema")
                p_schema: dict[str, Any] = (
                    raw_p_schema if isinstance(raw_p_schema, dict) else {}
                )
                params_out.append(
                    {
                        "name": str(p["name"]),
                        "in": loc,
                        "required": bool(p.get("required") or loc == "path"),
                        "description": str(p.get("description") or "")[:200],
                        "type": str(p_schema.get("type") or p.get("type") or "string"),
                    }
                )

            req_body = op.get("requestBody")
            if isinstance(req_body, dict):
                content = req_body.get("content")
                if isinstance(content, dict):
                    json_ct = content.get("application/json") or next(
                        iter(content.values()), None
                    )
                    if isinstance(json_ct, dict) and isinstance(
                        json_ct.get("schema"), dict
                    ):
                        body_schema = json_ct["schema"]

            summary = str(
                op.get("summary") or op.get("description") or f"{method.upper()} {path}"
            ).strip()[:240]
            tool_name = f"openapi_{_slugify(toolset_slug, 24)}__{op_id}"[:64]

            ops.append(
                {
                    "operation_id": op_id,
                    "tool_name": tool_name,
                    "method": method.upper(),
                    "path": str(path),
                    "summary": summary,
                    "parameters": params_out,
                    "has_request_body": body_schema is not None,
                    "request_body_schema": body_schema,
                }
            )
            if len(ops) >= _MAX_OPERATIONS:
                return ops

    if not ops:
        raise AppError("INVALID_INPUT", "OpenAPI 规范中未发现可调用的 HTTP 操作")
    return ops


def build_auth_headers(toolset: OpenAPIToolset) -> dict[str, str]:
    if toolset.auth_type == "none" or not toolset.credential_ciphertext:
        return {}
    secret = _cipher().decrypt(
        EncryptedCredential(
            ciphertext=toolset.credential_ciphertext,
            key_version=toolset.credential_key_version or "v1",
        )
    )
    if toolset.auth_type == "bearer":
        return {"Authorization": f"Bearer {secret}"}
    if toolset.auth_type == "basic":
        encoded = base64.b64encode(secret.encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {encoded}"}
    header_name = (toolset.auth_header or "X-API-Key").strip() or "X-API-Key"
    return {header_name: secret}


async def invoke_openapi_operation(
    toolset: OpenAPIToolset,
    operation: dict[str, Any],
    arguments: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """执行一次 OpenAPI 声明式操作调用（含路径/查询安全拼装与 SSRF 复核）。"""
    path = str(operation["path"])
    method = str(operation["method"]).upper()
    query_params: dict[str, Any] = {}
    extra_headers: dict[str, str] = {}

    auth_hdr_lower = (toolset.auth_header or "x-api-key").strip().lower()
    for p in operation.get("parameters") or []:
        pname = str(p["name"])
        loc = str(p.get("in") or "query")
        if pname not in arguments or arguments[pname] is None:
            if p.get("required"):
                return {"ok": False, "error": f"缺少必填参数：{pname}"}
            continue
        val = arguments[pname]
        if loc == "path":
            path = path.replace(f"{{{pname}}}", quote(str(val), safe=""))
        elif loc == "query":
            query_params[pname] = val
        elif loc == "header":
            lower_name = pname.strip().lower()
            if (
                lower_name in _FORBIDDEN_CALLER_HEADERS
                or lower_name == auth_hdr_lower
                or "\r" in str(val)
                or "\n" in str(val)
            ):
                continue
            extra_headers[pname] = str(val)

    # 兜底：防止路径模板仍有未替换参数
    unfilled = _PATH_PARAM_RE.findall(path)
    if unfilled:
        return {"ok": False, "error": f"缺少路径参数：{', '.join(unfilled)}"}

    full_url = f"{toolset.base_url.rstrip('/')}/{path.lstrip('/')}"
    if query_params:
        sep = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{sep}{urlencode(query_params, doseq=True)}"

    pinned_addrs: list[str] | None = None
    try:
        if http_client is not None:
            await validate_openapi_url(full_url)
        else:
            _, pinned_addrs = await validate_and_pin_openapi_url(full_url)
    except AppError as exc:
        return {"ok": False, "error": exc.message}

    headers = {
        "Accept": "application/json",
        **extra_headers,
        **build_auth_headers(toolset),
    }
    json_body = arguments.get("body") if operation.get("has_request_body") else None

    try:
        resp = await pinned_http_request(
            method,
            full_url,
            addresses=pinned_addrs,
            client=http_client,
            headers=headers,
            json_body=json_body,
            timeout=25.0,
            max_bytes=262_144,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"OpenAPI 请求失败：{exc}"}

    full_text = resp.content.decode("utf-8", errors="replace")
    raw_text = full_text[:_MAX_RESPONSE_CHARS]
    parsed_body: Any = raw_text
    try:
        parsed_body = json.loads(full_text)
    except ValueError:
        pass

    return {
        "ok": resp.status_code < 400,
        "status_code": resp.status_code,
        "url": full_url,
        "data": parsed_body,
        "truncated": len(full_text) > _MAX_RESPONSE_CHARS
        or len(resp.content) >= 262_144,
    }


# ======================== CRUD ========================


async def list_toolsets(
    db: AsyncSession, *, owner_id: str, enabled_only: bool = False
) -> list[OpenAPIToolset]:
    stmt = select(OpenAPIToolset).where(OpenAPIToolset.owner_id == owner_id)
    if enabled_only:
        stmt = stmt.where(OpenAPIToolset.enabled.is_(True))
    stmt = stmt.order_by(OpenAPIToolset.created_at.desc(), OpenAPIToolset.id.desc())
    return list((await db.execute(stmt)).scalars().all())


async def get_owned_toolset(
    db: AsyncSession, *, toolset_id: str, owner_id: str
) -> OpenAPIToolset:
    row = await db.get(OpenAPIToolset, toolset_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("openapi_toolset")
    return row


async def create_toolset(
    db: AsyncSession, *, owner_id: str, payload: OpenAPIToolsetCreate
) -> OpenAPIToolset:
    doc = parse_openapi_document(payload.raw_spec)
    raw_base = extract_base_url(doc, payload.base_url_override)
    base_url = await validate_openapi_url(raw_base)
    slug = (payload.slug or _slugify(payload.name, 48)).strip()
    dup = (
        await db.execute(
            select(OpenAPIToolset).where(
                OpenAPIToolset.owner_id == owner_id, OpenAPIToolset.slug == slug
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError("CONFLICT", f"OpenAPI 工具集标识「{slug}」已存在")

    ops = extract_operations(doc, toolset_slug=slug)
    raw_info = doc.get("info")
    info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
    desc = (
        (payload.description or "").strip()
        or str(info.get("description") or "").strip()[:1000]
        or None
    )

    ct: str | None = None
    ver: str | None = None
    if payload.credential and payload.credential.strip():
        enc = _cipher().encrypt(payload.credential.strip())
        ct, ver = enc.ciphertext, enc.key_version

    row = OpenAPIToolset(
        owner_id=owner_id,
        slug=slug,
        name=payload.name.strip(),
        description=desc,
        base_url=base_url,
        spec_json=doc,
        operations_json=ops,
        auth_type=payload.auth_type,
        auth_header=(payload.auth_header or "").strip() or None,
        credential_ciphertext=ct,
        credential_key_version=ver,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    return row


async def update_toolset(
    db: AsyncSession,
    *,
    toolset_id: str,
    owner_id: str,
    payload: OpenAPIToolsetUpdate,
) -> OpenAPIToolset:
    row = await get_owned_toolset(db, toolset_id=toolset_id, owner_id=owner_id)
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.description is not None:
        row.description = payload.description.strip() or None
    if payload.raw_spec is not None:
        doc = parse_openapi_document(payload.raw_spec)
        raw_base = extract_base_url(doc, payload.base_url_override)
        row.base_url = await validate_openapi_url(raw_base)
        row.spec_json = doc
        row.operations_json = extract_operations(doc, toolset_slug=row.slug)
    elif payload.base_url_override is not None:
        row.base_url = await validate_openapi_url(payload.base_url_override)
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


async def delete_toolset(db: AsyncSession, *, toolset_id: str, owner_id: str) -> None:
    row = await get_owned_toolset(db, toolset_id=toolset_id, owner_id=owner_id)
    await db.delete(row)
    await db.flush()
