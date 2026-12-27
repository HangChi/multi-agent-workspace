"""Integration coverage for external MCP validation outcomes."""

import pytest
from sqlalchemy import select

from app.executors.mcp_client import MCPProtocolError, MCPTool
from app.models.external_tool import ExternalToolServer, ExternalToolVersion


class FakeClient:
    def __init__(self, *, tools=None, initialize_error=None, list_error=None):
        self.tools = tools or []
        self.initialize_error = initialize_error
        self.list_error = list_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def initialize(self):
        if self.initialize_error:
            raise self.initialize_error
        return {"protocolVersion": "2025-06-18"}

    async def list_tools(self):
        if self.list_error:
            raise self.list_error
        return self.tools


async def _server(db_session, owner_id: str) -> ExternalToolServer:
    server = ExternalToolServer(
        owner_id=owner_id,
        created_by=owner_id,
        name="Validation Fixture",
        description="Fixture",
        endpoint_url="https://8.8.8.8/mcp",
        normalized_endpoint_url="https://8.8.8.8/mcp",
        maintainer="Test",
        auth_mode="none",
        status="draft",
    )
    db_session.add(server)
    await db_session.flush()
    return server


def _patch_endpoint(monkeypatch):
    from app.executors import mcp_security
    from app.executors.mcp_security import ValidatedEndpoint

    monkeypatch.setattr(
        mcp_security,
        "validate_endpoint",
        lambda url, **kwargs: ValidatedEndpoint(url, "8.8.8.8", 443, ("8.8.8.8",)),
    )


@pytest.mark.asyncio
async def test_unreachable_server_persists_safe_failed_validation(
    db_session, make_user, monkeypatch
):
    from app.services import external_validation_service

    user, _ = await make_user(role="admin")
    server = await _server(db_session, user.id)
    _patch_endpoint(monkeypatch)

    result = await external_validation_service.validate_server(
        db_session,
        server=server,
        requested_by=user.id,
        client_factory=lambda _endpoint, **_: FakeClient(
            initialize_error=TimeoutError()
        ),
    )
    assert result.status == "failed"
    assert result.connection_status == "failed"
    assert result.safe_error
    assert "8.8.8.8" not in result.safe_error
    assert server.status == "validation_failed"


@pytest.mark.asyncio
async def test_auth_failure_and_partial_discovery_are_classified_and_audited(
    db_session, make_user, monkeypatch
):
    from app.models.audit_log import AuditLog
    from app.services import external_validation_service

    user, _ = await make_user(role="admin")
    _patch_endpoint(monkeypatch)

    auth_server = await _server(db_session, user.id)
    auth_result = await external_validation_service.validate_server(
        db_session,
        server=auth_server,
        requested_by=user.id,
        client_factory=lambda _endpoint, **_: FakeClient(
            initialize_error=MCPProtocolError("authentication failed")
        ),
    )
    assert auth_result.status == "failed"
    assert auth_result.auth_status == "failed"

    partial_server = await _server(db_session, user.id)
    partial_server.endpoint_url = "https://8.8.8.8/other"
    partial_server.normalized_endpoint_url = "https://8.8.8.8/other"
    partial_result = await external_validation_service.validate_server(
        db_session,
        server=partial_server,
        requested_by=user.id,
        client_factory=lambda _endpoint, **_: FakeClient(
            tools=[MCPTool("valid", "valid", {"type": "object"}), object()]
        ),
    )
    assert partial_result.status == "partial"
    assert partial_result.discovered_count == 2
    assert partial_result.valid_count == 1

    await db_session.commit()
    audits = (
        (
            await db_session.execute(
                select(AuditLog).where(AuditLog.action == "external_server_validate")
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) >= 2
    assert all("authentication failed" not in str(audit.detail) for audit in audits)


@pytest.mark.asyncio
async def test_complete_discovery_creates_versions_and_digest_tracks_drift(
    db_session, make_user, monkeypatch
):
    from app.services import external_validation_service

    user, _ = await make_user(role="admin")
    _patch_endpoint(monkeypatch)
    server = await _server(db_session, user.id)
    first_tool = MCPTool("search", "Search v1", {"type": "object", "properties": {}})
    first = await external_validation_service.validate_server(
        db_session,
        server=server,
        requested_by=user.id,
        client_factory=lambda _endpoint, **_: FakeClient(tools=[first_tool]),
    )
    second_tool = MCPTool(
        "search",
        "Search v2",
        {"type": "object", "properties": {"q": {"type": "string"}}},
    )
    second = await external_validation_service.validate_server(
        db_session,
        server=server,
        requested_by=user.id,
        client_factory=lambda _endpoint, **_: FakeClient(tools=[second_tool]),
    )

    versions = (
        (
            await db_session.execute(
                select(ExternalToolVersion).where(
                    ExternalToolVersion.server_id == server.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert first.status == "passed"
    assert second.status == "partial"
    assert (
        second.safe_error
        == "MCP tool definitions changed; reviewer approval is required"
    )
    assert first.definition_digest != second.definition_digest
    assert len(versions) == 2
    assert {version.availability for version in versions} == {"stale", "valid"}


@pytest.mark.asyncio
async def test_schema_drift_can_be_approved_and_revalidated_without_deadlock(
    db_session, make_user, monkeypatch
):
    """回归：MCP schema 漂移产生 partial 后，审核员可批准新版本且再次校验不再死锁，且传入 connect_addresses。"""
    from app.services import external_validation_service, marketplace_service

    admin, _ = await make_user(role="admin")
    _patch_endpoint(monkeypatch)
    server = await _server(db_session, admin.id)

    seen_connect_addrs: list[tuple[str, ...] | None] = []

    def _factory(_endpoint, **kwargs):
        seen_connect_addrs.append(kwargs.get("connect_addresses"))
        return FakeClient(tools=current_tools)

    current_tools = [
        MCPTool("search", "Search v1", {"type": "object", "properties": {}})
    ]
    v1_rec = await external_validation_service.validate_server(
        db_session,
        server=server,
        requested_by=admin.id,
        client_factory=_factory,
    )
    assert v1_rec.status == "passed"
    assert seen_connect_addrs[-1] == ("8.8.8.8",)

    # 触发 schema 漂移
    current_tools = [
        MCPTool(
            "search",
            "Search v2",
            {"type": "object", "properties": {"q": {"type": "string"}}},
        )
    ]
    drift_rec = await external_validation_service.validate_server(
        db_session,
        server=server,
        requested_by=admin.id,
        client_factory=_factory,
    )
    assert drift_rec.status == "partial"
    assert server.current_validation_status == "partial"

    new_version = (
        await db_session.execute(
            select(ExternalToolVersion).where(
                ExternalToolVersion.server_id == server.id,
                ExternalToolVersion.availability == "valid",
            )
        )
    ).scalar_one()

    # 审核员批准漂移后的有效版本：不能因 partial 而永久 409 死锁
    approved = await marketplace_service.approve_listing(
        db_session,
        server_id=server.id,
        tool_version_id=new_version.id,
        reviewer_id=admin.id,
        reason="确认漂移后新版本安全可用",
    )
    assert approved["status"] == "published"
    await db_session.commit()
    await db_session.refresh(server)
    assert server.current_validation_status == "passed"

    # 再次对同一套工具执行校验：基线已推进为新 digest，必须 passed 而非继续 partial
    third_rec = await external_validation_service.validate_server(
        db_session,
        server=server,
        requested_by=admin.id,
        client_factory=_factory,
    )
    assert third_rec.status == "passed"
