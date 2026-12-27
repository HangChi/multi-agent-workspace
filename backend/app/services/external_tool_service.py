"""Owner-scoped registration and safe projection for external MCP servers."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.executors.mcp_security import validate_endpoint_async
from app.models.external_tool import ExternalToolServer, ExternalToolVersion
from app.models.external_validation import ServerValidation
from app.schemas.external_tool import ExternalServerCreate, ExternalServerUpdate
from app.services.external_audit_service import write_external_audit
from app.services.external_credential_service import create_credential
from app.services.external_observability import observe_destination_change


def _safe_server(
    server: ExternalToolServer,
    *,
    last_validation: ServerValidation | None = None,
    validations_loaded: bool = True,
) -> dict:
    if validations_loaded:
        validations = server.validations
        last = (
            max(validations, key=lambda item: item.started_at) if validations else None
        )
    else:
        last = last_validation
    return {
        "id": server.id,
        "owner_id": server.owner_id,
        "name": server.name,
        "description": server.description,
        "endpoint_url": server.endpoint_url,
        # 024：传输形态与 stdio 启动参数（command/args 非敏感，env_keys 只有名字）
        "transport": server.transport,
        "command": server.command,
        "args": list(server.args or []),
        "env_keys": list(server.env_keys or []),
        "source_url": server.source_url,
        "maintainer": server.maintainer,
        "auth_mode": server.auth_mode,
        "status": server.status,
        "created_at": server.created_at.isoformat()
        if server.created_at
        else datetime.now(UTC).isoformat(),
        "updated_at": server.updated_at.isoformat()
        if server.updated_at
        else datetime.now(UTC).isoformat(),
        "last_validated_at": server.last_validated_at.isoformat()
        if server.last_validated_at
        else None,
        "current_validation_status": server.current_validation_status,
        "tools": [
            {
                "id": tool.id,
                "external_name": tool.external_name,
                "stable_name": tool.stable_name,
                "version": tool.version,
                "description": tool.description,
                "input_schema": tool.input_schema,
                "output_schema": tool.output_schema,
                "required_permissions": tool.required_permissions,
                "definition_hash": tool.definition_hash,
                "availability": tool.availability,
                "discovered_at": tool.discovered_at,
                "listing_id": tool.listings[0].id if tool.listings else None,
                "listing_status": tool.listings[0].status if tool.listings else None,
            }
            for tool in server.tools
        ],
        "credentials": [
            {
                "id": credential.id,
                "label": credential.label,
                "kind": credential.kind,
                "header_name": credential.header_name,
                "status": credential.status,
                "key_version": credential.key_version,
                "last_used_at": credential.last_used_at.isoformat()
                if credential.last_used_at
                else None,
            }
            for credential in server.credentials
        ],
        "last_validation": (
            {
                "id": last.id,
                "status": last.status,
                "connection_status": last.connection_status,
                "auth_status": last.auth_status,
                "discovery_status": last.discovery_status,
                "discovered_count": last.discovered_count,
                "valid_count": last.valid_count,
                "safe_error": last.safe_error,
                "started_at": last.started_at.isoformat(),
                "completed_at": last.completed_at.isoformat()
                if last.completed_at
                else None,
            }
            if last
            else None
        ),
    }


async def create_server(
    db: AsyncSession, *, owner_id: str, created_by: str, payload: ExternalServerCreate
) -> ExternalToolServer:
    if payload.transport == "stdio":
        # 024：stdio 不做 URL 校验（没有 URL）。归一化键用「命令 + 参数」，
        # 这样同一台机器上同一个命令只登记一次，参数不同算不同 server。
        normalized = (
            "stdio://" + " ".join([payload.command or "", *payload.args]).strip()
        )
    else:
        try:
            normalized = (await validate_endpoint_async(payload.endpoint_url or "")).url
        except ValueError as exc:
            raise AppError("INVALID_INPUT", str(exc)) from exc
    existing = await db.scalar(
        select(ExternalToolServer.id).where(
            ExternalToolServer.owner_id == owner_id,
            ExternalToolServer.normalized_endpoint_url == normalized,
        )
    )
    if existing:
        raise AppError("CONFLICT", "该外部服务器 endpoint 已登记")
    server = ExternalToolServer(
        owner_id=owner_id,
        created_by=created_by,
        name=payload.name.strip(),
        description=payload.description.strip(),
        transport=payload.transport,
        command=payload.command,
        args=list(payload.args),
        env_keys=list(payload.env_keys),
        endpoint_url=payload.endpoint_url or normalized,
        normalized_endpoint_url=normalized,
        source_url=str(payload.source_url) if payload.source_url else None,
        maintainer=payload.maintainer.strip(),
        auth_mode=payload.auth_mode,
        status="pending_review",
    )
    db.add(server)
    try:
        await db.flush()
    except IntegrityError as exc:
        raise AppError("CONFLICT", "该外部服务器 endpoint 已登记") from exc
    if payload.credential:
        await create_credential(
            db,
            server_id=server.id,
            owner_id=owner_id,
            created_by=created_by,
            label=payload.credential.label,
            kind=payload.credential.kind,
            value=payload.credential.value,
            header_name=payload.credential.header_name,
        )
    await write_external_audit(
        db,
        user_id=created_by,
        action="external_server_register",
        target_type="external_tool_server",
        target_id=server.id,
        detail={"name": server.name, "auth_mode": server.auth_mode},
    )
    await db.flush()
    return await get_server(db, server_id=server.id, owner_id=owner_id, is_admin=True)


async def list_servers(
    db: AsyncSession,
    *,
    owner_id: str,
    is_admin: bool,
    status: str | None,
    q: str | None,
    page: int,
    page_size: int,
) -> tuple[list[dict], int]:
    filters = [] if is_admin else [ExternalToolServer.owner_id == owner_id]
    if status:
        filters.append(ExternalToolServer.status == status)
    if q:
        from app.core.sql_utils import LIKE_ESCAPE_CHAR, escape_like_contains

        filters.append(
            ExternalToolServer.name.ilike(
                escape_like_contains(q), escape=LIKE_ESCAPE_CHAR
            )
        )
    total = int(
        (
            await db.execute(
                select(func.count()).select_from(ExternalToolServer).where(*filters)
            )
        ).scalar_one()
    )
    rows = (
        (
            await db.execute(
                select(ExternalToolServer)
                .options(
                    selectinload(ExternalToolServer.credentials),
                    selectinload(ExternalToolServer.tools).selectinload(
                        ExternalToolVersion.listings
                    ),
                )
                .where(*filters)
                .order_by(ExternalToolServer.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return [], total

    latest_validation_ids = (
        select(
            ServerValidation.id.label("id"),
            func.row_number()
            .over(
                partition_by=ServerValidation.server_id,
                order_by=(
                    ServerValidation.started_at.desc(),
                    ServerValidation.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(ServerValidation.server_id.in_([row.id for row in rows]))
        .subquery()
    )
    latest_validations = (
        (
            await db.execute(
                select(ServerValidation)
                .join(
                    latest_validation_ids,
                    ServerValidation.id == latest_validation_ids.c.id,
                )
                .where(latest_validation_ids.c.row_number == 1)
            )
        )
        .scalars()
        .all()
    )
    latest_by_server = {
        validation.server_id: validation for validation in latest_validations
    }
    return [
        _safe_server(
            row, last_validation=latest_by_server.get(row.id), validations_loaded=False
        )
        for row in rows
    ], total


async def get_server(
    db: AsyncSession, *, server_id: str, owner_id: str, is_admin: bool = False
) -> ExternalToolServer:
    # tools.listings is part of the projection (`_safe_server` reads each tool's
    # listing), so it must be eager-loaded like the collections beside it. Leaving
    # it lazy makes the read-back of a freshly loaded server raise
    # MissingGreenlet instead of returning the server, which is only invisible in
    # tests that build the whole graph in one session.
    stmt = (
        select(ExternalToolServer)
        .options(
            selectinload(ExternalToolServer.credentials),
            selectinload(ExternalToolServer.validations),
            selectinload(ExternalToolServer.tools).selectinload(
                ExternalToolVersion.listings
            ),
        )
        .where(ExternalToolServer.id == server_id)
    )
    if not is_admin:
        stmt = stmt.where(ExternalToolServer.owner_id == owner_id)
    server = (await db.execute(stmt)).scalars().first()
    if server is None:
        raise_for_missing("external_server")
    return server


async def update_server(
    db: AsyncSession, *, server: ExternalToolServer, payload: ExternalServerUpdate
) -> ExternalToolServer:
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("endpoint_url"):
        try:
            endpoint = await validate_endpoint_async(changes["endpoint_url"])
        except ValueError as exc:
            raise AppError("INVALID_INPUT", str(exc)) from exc
        duplicate = await db.scalar(
            select(ExternalToolServer.id).where(
                ExternalToolServer.owner_id == server.owner_id,
                ExternalToolServer.normalized_endpoint_url == endpoint.url,
                ExternalToolServer.id != server.id,
            )
        )
        if duplicate:
            raise AppError("CONFLICT", "该外部服务器 endpoint 已登记")
        server.endpoint_url = changes["endpoint_url"]
        server.normalized_endpoint_url = endpoint.url
        observe_destination_change()
        server.status = "draft"
        server.current_validation_status = None
    for field in ("name", "description", "source_url", "maintainer"):
        if field in changes:
            setattr(server, field, changes[field])
    server.updated_at = datetime.now(UTC)
    await db.flush()
    return await get_server(
        db, server_id=server.id, owner_id=server.owner_id, is_admin=True
    )


def server_projection(server: ExternalToolServer) -> dict:
    return _safe_server(server)
