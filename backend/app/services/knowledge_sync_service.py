"""全局知识库外部数据源增量同步服务（052）。

支持两类受控数据源：
1. `url`：单个文档 URL（Markdown / 纯文本 / PDF / Docx / XLSX / PPTX / JSON / HTML）；
   严格经 `net_guard` SSRF 校验（防私网与云元数据），可选加密自定义认证头；
2. `git_repo`：复用项目已绑定的 `ProjectGitRepo`（已含 SSRF 校验与 Fernet 加密 PAT），
   浅克隆至临时目录后扫描指定 `path_prefix` 下 ≤50 篇受支持文档文件并立即销毁临时目录。

所有拉取出的文档均计算 `content_hash`：
- 哈希与已有同步文档一致 → 直接跳过（零重建切片、零 Embedding 成本）；
- 哈希变化 → 原地更新文档并调用 `sync_kb_document_chunks` 增量重建切片；
- 首次出现 → 新增 `KnowledgeDocument`（绑定 `sync_source_id` 与 `external_key`）。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.config import settings
from app.core.net_guard import NetGuardError, pinned_http_request, validate_and_pin_url
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.models.coding_workflow import ProjectGitRepo
from app.models.knowledge_base import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeSyncSource,
)
from app.schemas.knowledge_base import (
    KnowledgeSyncRunOut,
    KnowledgeSyncSourceCreate,
    KnowledgeSyncSourceOut,
    KnowledgeSyncSourceUpdate,
)
from app.services import (
    document_parser,
    git_workflow_service,
    knowledge_base_service,
    project_member_service,
)
from app.services.project_context_service import compute_content_hash

logger = structlog.get_logger(__name__)

MAX_SYNC_URL_BYTES = 10 * 1024 * 1024
MAX_SYNC_GIT_FILES = 50
MAX_SYNC_GIT_FILE_BYTES = 2 * 1024 * 1024
_SYNC_ALLOWED_EXTS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
    }
)


def _cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def _encrypt_token(raw: str | None) -> tuple[str | None, str | None]:
    clean = (raw or "").strip()
    if not clean:
        return None, None
    enc = _cipher().encrypt(clean)
    return enc.ciphertext, enc.key_version


def _decrypt_token(ciphertext: str | None, key_version: str | None) -> str | None:
    if not ciphertext:
        return None
    return _cipher().decrypt(
        EncryptedCredential(ciphertext=ciphertext, key_version=key_version or "v1")
    )


def to_sync_source_out(row: KnowledgeSyncSource) -> KnowledgeSyncSourceOut:
    data = KnowledgeSyncSourceOut.model_validate(row).model_dump()
    data["has_auth_token"] = bool(row.auth_token_ciphertext)
    return KnowledgeSyncSourceOut(**data)


def is_sync_source_due(
    *,
    sync_interval: str,
    last_synced_at: datetime | None,
    now: datetime | None = None,
) -> bool:
    """判定周期同步源在当前时刻是否到期（manual 恒返回 False）。"""
    if sync_interval == "manual":
        return False
    current = now or datetime.now(UTC)
    if last_synced_at is None:
        return True
    delta = timedelta(hours=1) if sync_interval == "hourly" else timedelta(hours=24)
    return (current - last_synced_at) >= delta


def _clean_path_prefix(raw: str | None) -> str | None:
    cleaned = (raw or "").strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        return None
    if ".." in cleaned.split("/"):
        raise AppError("INVALID_INPUT", "路径前缀不得包含目录穿越片段 `..`")
    return cleaned.rstrip("/")


async def list_sync_sources(
    db: AsyncSession, kb_id: str, user_id: str
) -> list[KnowledgeSyncSourceOut]:
    await knowledge_base_service.get_owned_kb(db, kb_id, user_id)
    rows = list(
        (
            await db.execute(
                select(KnowledgeSyncSource)
                .where(KnowledgeSyncSource.knowledge_base_id == kb_id)
                .order_by(KnowledgeSyncSource.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [to_sync_source_out(r) for r in rows]


async def create_sync_source(
    db: AsyncSession,
    kb_id: str,
    user_id: str,
    payload: KnowledgeSyncSourceCreate,
) -> KnowledgeSyncSourceOut:
    await knowledge_base_service.get_owned_kb(db, kb_id, user_id)
    normalized_url: str | None = None
    project_id: str | None = None
    path_prefix = _clean_path_prefix(payload.path_prefix)

    if payload.source_type == "url":
        raw_url = (payload.url or "").strip()
        if not raw_url:
            raise AppError("INVALID_INPUT", "URL 同步源必须填写有效的 url 地址")
        try:
            normalized_url, _ = await validate_and_pin_url(
                raw_url, allow_private_hosts=settings.notification_allow_private_hosts
            )
        except NetGuardError as exc:
            raise AppError("INVALID_INPUT", f"同步源地址未通过安全校验：{exc}") from exc
    else:
        project_id = (payload.project_id or "").strip() or None
        if not project_id:
            raise AppError("INVALID_INPUT", "Git 仓库同步源必须选择关联项目")
        if not await project_member_service.is_participant(db, project_id, user_id):
            raise_for_missing("project")
        repo = await db.scalar(
            select(ProjectGitRepo).where(ProjectGitRepo.project_id == project_id)
        )
        if repo is None or not repo.enabled:
            raise AppError("INVALID_INPUT", "所选项目尚未绑定启用的 Git 仓库")

    ct, kv = _encrypt_token(payload.auth_token)
    row = KnowledgeSyncSource(
        knowledge_base_id=kb_id,
        name=payload.name.strip(),
        source_type=payload.source_type,
        url=normalized_url,
        project_id=project_id,
        path_prefix=path_prefix,
        sync_interval=payload.sync_interval,
        auth_header_name=(payload.auth_header_name or "").strip() or None,
        auth_token_ciphertext=ct,
        auth_token_key_version=kv,
        enabled=payload.enabled,
        created_by=user_id,
    )
    db.add(row)
    await db.flush()
    return to_sync_source_out(row)


async def update_sync_source(
    db: AsyncSession,
    kb_id: str,
    source_id: str,
    user_id: str,
    payload: KnowledgeSyncSourceUpdate,
) -> KnowledgeSyncSourceOut:
    await knowledge_base_service.get_owned_kb(db, kb_id, user_id)
    row = await db.get(KnowledgeSyncSource, source_id)
    if row is None or row.knowledge_base_id != kb_id:
        raise_for_missing("sync_source")

    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.url is not None and row.source_type == "url":
        try:
            normalized_url, _ = await validate_and_pin_url(
                payload.url.strip(),
                allow_private_hosts=settings.notification_allow_private_hosts,
            )
        except NetGuardError as exc:
            raise AppError("INVALID_INPUT", f"同步源地址未通过安全校验：{exc}") from exc
        row.url = normalized_url
    if payload.path_prefix is not None:
        row.path_prefix = _clean_path_prefix(payload.path_prefix)
    if payload.sync_interval is not None:
        row.sync_interval = payload.sync_interval
    if payload.auth_header_name is not None:
        row.auth_header_name = payload.auth_header_name.strip() or None
    if payload.auth_token is not None:
        ct, kv = _encrypt_token(payload.auth_token)
        row.auth_token_ciphertext = ct
        row.auth_token_key_version = kv
    if payload.enabled is not None:
        row.enabled = payload.enabled

    row.updated_at = datetime.now(UTC)
    await db.flush()
    return to_sync_source_out(row)


async def delete_sync_source(
    db: AsyncSession, kb_id: str, source_id: str, user_id: str
) -> None:
    await knowledge_base_service.get_owned_kb(db, kb_id, user_id)
    row = await db.get(KnowledgeSyncSource, source_id)
    if row is None or row.knowledge_base_id != kb_id:
        raise_for_missing("sync_source")
    await db.delete(row)
    await db.flush()


async def _upsert_synced_document(
    db: AsyncSession,
    *,
    kb: KnowledgeBase,
    source: KnowledgeSyncSource,
    external_key: str,
    title: str,
    content: str,
    source_filename: str | None = None,
    source_mime: str | None = None,
) -> str:
    """按 `(sync_source_id, external_key)` 与 `content_hash` 增量入库，返回 created/updated/skipped。"""
    clean_content = content.strip()
    if not clean_content:
        return "skipped"
    new_hash = compute_content_hash(title[:200], clean_content)

    existing = (
        await db.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.knowledge_base_id == kb.id,
                KnowledgeDocument.sync_source_id == source.id,
                KnowledgeDocument.external_key == external_key[:500],
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        if existing.content_hash == new_hash:
            return "skipped"
        existing.title = title[:200]
        existing.content = clean_content
        existing.content_hash = new_hash
        existing.char_count = len(clean_content)
        existing.source_filename = source_filename or existing.source_filename
        existing.source_mime = source_mime or existing.source_mime
        existing.updated_at = datetime.now(UTC)
        chunks = await knowledge_base_service.sync_kb_document_chunks(db, kb, existing)
        existing.chunk_count = len(chunks)
        await db.flush()
        return "updated"

    doc = KnowledgeDocument(
        knowledge_base_id=kb.id,
        title=title[:200],
        source_filename=(source_filename or "")[:255] or None,
        source_mime=(source_mime or "")[:120] or None,
        sync_source_id=source.id,
        external_key=external_key[:500],
        content=clean_content,
        content_hash=new_hash,
        char_count=len(clean_content),
        chunk_count=0,
        created_by=source.created_by,
    )
    db.add(doc)
    await db.flush()
    chunks = await knowledge_base_service.sync_kb_document_chunks(db, kb, doc)
    doc.chunk_count = len(chunks)
    await db.flush()
    return "created"


async def _fetch_url_source_items(
    source: KnowledgeSyncSource,
) -> list[tuple[str, str, str, str | None, str | None]]:
    """拉取 URL 同步源内容并返回 `[(external_key, title, content, filename, mime)]`。"""
    raw_url = (source.url or "").strip()
    if not raw_url:
        raise AppError("INVALID_INPUT", "URL 同步源缺少目标地址")
    pinned_url, addrs = await validate_and_pin_url(
        raw_url, allow_private_hosts=settings.notification_allow_private_hosts
    )
    headers: dict[str, str] = {"User-Agent": "AgentWorkbench-KBSync/0.52"}
    token = _decrypt_token(source.auth_token_ciphertext, source.auth_token_key_version)
    if token:
        header_name = source.auth_header_name or "Authorization"
        headers[header_name] = (
            token
            if header_name.lower() != "authorization" or " " in token
            else f"Bearer {token}"
        )

    resp = await pinned_http_request(
        "GET",
        pinned_url,
        addresses=addrs,
        headers=headers,
        timeout=20.0,
        max_bytes=MAX_SYNC_URL_BYTES,
    )
    if resp.status_code >= 400:
        raise AppError("BAD_GATEWAY", f"拉取文档 URL 失败（HTTP {resp.status_code}）")

    content_type = resp.headers.get("content-type", "text/plain")
    parsed_path = urlparse(pinned_url).path
    filename = os.path.basename(parsed_path) or f"{source.name}.txt"
    detail = document_parser.extract_knowledge_detail(
        filename, content_type, resp.content
    )
    text = detail.text
    if not text and "html" in content_type.lower():
        raw_html = resp.content.decode("utf-8", errors="replace")
        import re

        stripped = re.sub(
            r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", raw_html, flags=re.IGNORECASE
        )
        stripped = re.sub(r"<[^>]+>", " ", stripped)
        text = re.sub(r"\s+", " ", stripped).strip()[:200_000]
    if not text:
        raise AppError("INVALID_INPUT", document_parser.format_extract_error(detail))
    return [(pinned_url, source.name, text, filename, content_type.split(";", 1)[0])]


def _clone_and_read_git_docs(
    repo_url: str,
    *,
    branch: str,
    token: str | None,
    path_prefix: str | None,
) -> list[tuple[str, str, str, str, str]]:
    """在临时目录浅克隆受控 Git 仓库并提取目录前缀内 ≤50 篇文档文件。"""
    clone_url = repo_url
    if token and clone_url.startswith(("http://", "https://")):
        parsed = urlparse(clone_url)
        if not parsed.username:
            clone_url = f"{parsed.scheme}://oauth2:{token}@{parsed.netloc}{parsed.path}"

    items: list[tuple[str, str, str, str, str]] = []
    with tempfile.TemporaryDirectory(prefix="aw-kbsync-") as tmpdir:
        cmd = [
            "git",
            "clone",
            "--depth",
            "1",
            "--single-branch",
            "--branch",
            branch,
            clone_url,
            tmpdir,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except subprocess.TimeoutExpired as exc:
            raise AppError("BAD_GATEWAY", "Git 同步拉取超时（45s）") from exc
        except OSError as exc:
            msg = str(exc).replace(token or "\x00", "***")
            raise AppError("BAD_GATEWAY", f"Git 同步拉取失败：{msg[:240]}") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").replace(token or "\x00", "***")
            raise AppError("BAD_GATEWAY", f"Git 同步拉取失败：{err[:240]}")

        root = Path(tmpdir)
        root_resolved = root.resolve()
        scan_root = (root / path_prefix) if path_prefix else root
        if not scan_root.exists() or not scan_root.is_dir():
            return []
        if not scan_root.resolve().is_relative_to(root_resolved):
            raise AppError("INVALID_INPUT", "path_prefix 越界，不允许跳出仓库根目录")

        for file_path in sorted(scan_root.rglob("*")):
            if len(items) >= MAX_SYNC_GIT_FILES:
                break
            if file_path.is_symlink():
                continue
            try:
                resolved_file = file_path.resolve(strict=True)
            except OSError:
                continue
            if not resolved_file.is_relative_to(root_resolved):
                continue
            if not resolved_file.is_file():
                continue
            if ".git" in file_path.parts:
                continue
            if file_path.suffix.lower() not in _SYNC_ALLOWED_EXTS:
                continue
            if resolved_file.stat().st_size > MAX_SYNC_GIT_FILE_BYTES:
                continue
            raw = resolved_file.read_bytes()
            rel = str(file_path.relative_to(root)).replace("\\", "/")
            detail = document_parser.extract_knowledge_detail(file_path.name, "", raw)
            if detail.text:
                items.append((rel, rel, detail.text, file_path.name, "text/plain"))
    return items


async def _fetch_git_source_items(
    db: AsyncSession, source: KnowledgeSyncSource
) -> list[tuple[str, str, str, str | None, str | None]]:
    if not source.project_id:
        raise AppError("INVALID_INPUT", "Git 同步源未关联项目")
    repo = await db.scalar(
        select(ProjectGitRepo).where(ProjectGitRepo.project_id == source.project_id)
    )
    if repo is None or not repo.enabled:
        raise AppError("INVALID_INPUT", "关联项目未配置启用的 Git 仓库")
    validated_url = await git_workflow_service.validate_git_repo_url(repo.repo_url)
    token = _decrypt_token(repo.token_ciphertext, repo.token_key_version)
    raw_items = await asyncio.to_thread(
        _clone_and_read_git_docs,
        validated_url,
        branch=repo.default_branch or "main",
        token=token,
        path_prefix=source.path_prefix,
    )
    return [(k, t, c, fn, m) for k, t, c, fn, m in raw_items]


async def execute_sync_source(
    db: AsyncSession,
    *,
    kb: KnowledgeBase,
    source: KnowledgeSyncSource,
) -> KnowledgeSyncRunOut:
    """执行单个知识库同步源的增量拉取与分块入库，并持久化状态与统计。"""
    now = datetime.now(UTC)
    created = 0
    updated = 0
    skipped = 0
    try:
        if source.source_type == "url":
            fetched = await _fetch_url_source_items(source)
        else:
            fetched = await _fetch_git_source_items(db, source)

        for ext_key, title, content, filename, mime in fetched:
            outcome = await _upsert_synced_document(
                db,
                kb=kb,
                source=source,
                external_key=ext_key,
                title=title,
                content=content,
                source_filename=filename,
                source_mime=mime,
            )
            if outcome == "created":
                created += 1
            elif outcome == "updated":
                updated += 1
            else:
                skipped += 1

        source.last_synced_at = now
        source.last_status = "ok"
        source.last_error = None
        source.last_stats_json = {
            "created": created,
            "updated": updated,
            "skipped": skipped,
        }
        source.updated_at = now
        await db.flush()
        return KnowledgeSyncRunOut(
            source_id=source.id,
            status="ok",
            created=created,
            updated=updated,
            skipped=skipped,
            synced_at=now,
        )
    except Exception as exc:  # noqa: BLE001
        import re as _re

        raw_msg = exc.message if isinstance(exc, AppError) else str(exc)[:300]
        err_msg = _re.sub(r"://[^@\s/]+@", "://***@", raw_msg)
        source.last_synced_at = now
        source.last_status = "failed"
        source.last_error = err_msg
        source.last_stats_json = {
            "created": created,
            "updated": updated,
            "skipped": skipped,
        }
        source.updated_at = now
        await db.flush()
        return KnowledgeSyncRunOut(
            source_id=source.id,
            status="failed",
            created=created,
            updated=updated,
            skipped=skipped,
            error=err_msg,
            synced_at=now,
        )


async def trigger_sync_source_now(
    db: AsyncSession, kb_id: str, source_id: str, user_id: str
) -> KnowledgeSyncRunOut:
    kb = await knowledge_base_service.get_owned_kb(db, kb_id, user_id)
    source = await db.get(KnowledgeSyncSource, source_id)
    if source is None or source.knowledge_base_id != kb_id:
        raise_for_missing("sync_source")
    return await execute_sync_source(db, kb=kb, source=source)


async def scan_due_sync_sources(db: AsyncSession) -> dict[str, int]:
    """扫描到期且启用的周期同步源并顺序增量同步（供 Celery Beat 每小时触发）。"""
    rows = list(
        (
            await db.execute(
                select(KnowledgeSyncSource).where(
                    KnowledgeSyncSource.enabled.is_(True),
                    KnowledgeSyncSource.sync_interval.in_(["hourly", "daily"]),
                )
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    scanned = 0
    succeeded = 0
    failed = 0
    for source in rows:
        if not is_sync_source_due(
            sync_interval=source.sync_interval,
            last_synced_at=source.last_synced_at,
            now=now,
        ):
            continue
        kb = await db.get(KnowledgeBase, source.knowledge_base_id)
        if kb is None or not kb.enabled:
            continue
        scanned += 1
        res = await execute_sync_source(db, kb=kb, source=source)
        if res.status == "ok":
            succeeded += 1
        else:
            failed += 1
    return {"scanned": scanned, "succeeded": succeeded, "failed": failed}
