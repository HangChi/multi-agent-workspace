"""项目 Git 仓库绑定、隔离 Worktree、Unified Diff 解析与一键提 PR/MR 服务（048）。

安全边界：
1. Git 仓库 URL 与 PR API 出站请求强制经 `net_guard` SSRF 校验（禁止云元数据，默认拦截内网）；
2. 访问令牌（PAT）使用 `CredentialCipher`（Fernet 多版本密钥环）加密落库，对外永不回传明文；
3. Worktree 目录名与分支名严格白名单字符过滤，防止路径遍历与 Git 选项注入（如 `-` 开头分支）。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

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
from app.models.coding_workflow import ProjectGitRepo, RunCodeChange
from app.models.project import Project
from app.models.request import Request
from app.models.run import Run
from app.schemas.coding_workflow import (
    CodeReviewIn,
    CreatePullRequestIn,
    DiffInlineCommentCreate,
    DiffInlineCommentPatch,
    FileConflictPeer,
    ProjectCodeConflictPair,
    ProjectCodeConflictsOut,
    ProjectGitRepoOut,
    ProjectGitRepoUpsert,
    RunCodeConflictReport,
)
from app.services import project_member_service

_SAFE_BRANCH_RE = re.compile(r"^[a-zA-Z0-9._/-]{1,100}$")
_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_MAX_DIFF_CHARS = 262_144


# ---------- 安全校验与工具函数 ----------


def _validate_branch_name(name: str, *, field_label: str) -> str:
    clean = (name or "").strip()
    if (
        not clean
        or clean.startswith("-")
        or ".." in clean
        or not _SAFE_BRANCH_RE.match(clean)
    ):
        raise AppError("INVALID_INPUT", f"{field_label} 格式不合法: {name!r}")
    return clean


async def validate_and_pin_git_url(raw_url: str) -> tuple[str, list[str]]:
    """校验 Git / PR API 地址并返回 `(规范化 URL, 可直连 IP 列表)`。"""
    clean = (raw_url or "").strip()
    if not clean:
        raise AppError("INVALID_INPUT", "repo_url 不能为空")
    try:
        return await validate_and_pin_url(
            clean, allow_private_hosts=settings.notification_allow_private_hosts
        )
    except NetGuardError as exc:
        raise AppError("INVALID_INPUT", f"Git 仓库地址未通过安全校验：{exc}") from exc
    except Exception as exc:
        raise AppError("INVALID_INPUT", f"Git 仓库地址不合法：{exc}") from exc


async def validate_git_repo_url(raw_url: str) -> str:
    """校验 Git 仓库地址：默认仅允许通过 SSRF 检查的 http/https 仓库地址。"""
    clean = (raw_url or "").strip()
    if not clean:
        raise AppError("INVALID_INPUT", "repo_url 不能为空")
    if clean.startswith(("file://", "/")) and settings.git_allow_local_repos:
        return clean
    normalized, _ = await validate_and_pin_git_url(clean)
    return normalized


def parse_unified_diff(diff_text: str) -> tuple[list[dict[str, Any]], str]:
    """解析标准 Unified Diff，提取逐文件增删行统计与摘要字符串。"""
    if not diff_text or not diff_text.strip():
        return [], ""

    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for line in diff_text.splitlines():
        m = _DIFF_HEADER_RE.match(line)
        if m:
            if current is not None:
                files.append(current)
            current = {
                "path": m.group(2),
                "status": "modified",
                "additions": 0,
                "deletions": 0,
            }
            continue
        if current is None:
            continue
        if line.startswith("new file mode"):
            current["status"] = "added"
        elif line.startswith("deleted file mode"):
            current["status"] = "deleted"
        elif line.startswith("rename to "):
            current["status"] = "renamed"
            current["path"] = line[len("rename to ") :].strip()
        elif line.startswith("+") and not line.startswith("+++ "):
            current["additions"] += 1
        elif line.startswith("-") and not line.startswith("--- "):
            current["deletions"] += 1

    if current is not None:
        files.append(current)

    total_add = sum(int(f["additions"]) for f in files)
    total_del = sum(int(f["deletions"]) for f in files)
    stat = f"{len(files)} 个文件变更，+{total_add} / -{total_del}" if files else ""
    return files, stat


def build_coding_qa_review_graph_spec(
    *,
    coder_agent_id: str,
    qa_agent_id: str,
) -> dict[str, Any]:
    """构造「编码 Agent -> 独立 QA Agent 审查」标准双节点 DAG 图谱规范（048）。"""
    return {
        "nodes": [
            {
                "id": "coder",
                "agent_id": coder_agent_id,
                "label": "Coding Agent（代码实现与自测）",
                "prompt_appendix": (
                    "请在隔离分支中完成代码实现并运行测试，输出改动摘要与验证结论。"
                ),
            },
            {
                "id": "qa_review",
                "agent_id": qa_agent_id,
                "label": "QA Reviewer（独立 Diff 审查）",
                "prompt_appendix": (
                    "请仔细审查上游 Coding Agent 产出的代码 Diff 与测试结果，"
                    "逐项检查安全性、边界条件、性能与回归风险，并给出明确的【通过 / 需修改】评审意见。"
                ),
            },
        ],
        "edges": [{"source": "coder", "target": "qa_review"}],
    }


def format_code_change_for_qa_prompt(change: RunCodeChange) -> str:
    """将上游 Coding Run 的 Diff 与测试摘要格式化为下游 QA Agent 的审查上下文。"""
    lines = [
        "## 上游代码变更与测试结果（供独立 QA 审查）",
        f"- 运行时：`{change.runtime_type}`",
        f"- 分支：`{change.base_branch}` ← `{change.head_branch}`"
        + (f"（Commit `{change.commit_sha}`）" if change.commit_sha else ""),
    ]
    if change.diff_stat:
        lines.append(f"- 变更统计：{change.diff_stat}")
    if change.test_command:
        status_str = (
            "通过 (exit 0)"
            if change.test_exit_code == 0
            else f"失败 (exit {change.test_exit_code})"
        )
        lines.append(f"- 测试命令：`{change.test_command}` → {status_str}")
    if change.files_changed_json:
        lines.append("### 变更文件清单")
        for f in change.files_changed_json[:30]:
            lines.append(
                f"- `{f.get('path')}` ({f.get('status')}, +{f.get('additions', 0)}/-{f.get('deletions', 0)})"
            )
    if change.unified_diff:
        snippet = change.unified_diff[:8000]
        suffix = "\n…（Diff 过长已截断）" if len(change.unified_diff) > 8000 else ""
        lines.append(f"### Unified Diff\n```diff\n{snippet}{suffix}\n```")
    return "\n".join(lines)


# ---------- 隔离 Git Worktree 管理器 ----------


class IsolatedGitWorktree:
    """隔离 Git Worktree 上下文管理器：在独立分支目录中执行并强制清理。"""

    def __init__(
        self,
        *,
        source_repo_dir: str | Path,
        run_id: str,
        base_branch: str = "main",
        branch_prefix: str = "aw/",
        worktree_root: str | Path | None = None,
    ) -> None:
        self.source_repo_dir = Path(source_repo_dir)
        self.base_branch = _validate_branch_name(base_branch, field_label="base_branch")
        prefix = _validate_branch_name(branch_prefix, field_label="branch_prefix")
        safe_suffix = re.sub(r"[^a-zA-Z0-9]", "", run_id)[:12] or "run"
        self.head_branch = f"{prefix.rstrip('/')}/{safe_suffix}"
        root = Path(worktree_root or settings.git_worktree_base_dir)
        self.worktree_dir = root / f"wt-{safe_suffix}"

    def enter(self) -> Path:
        self.worktree_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.worktree_dir.exists():
            shutil.rmtree(self.worktree_dir, ignore_errors=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(self.source_repo_dir),
                "worktree",
                "add",
                "-B",
                self.head_branch,
                str(self.worktree_dir),
                self.base_branch,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return self.worktree_dir

    def collect_diff(self) -> tuple[str, str | None]:
        diff_proc = subprocess.run(
            ["git", "-C", str(self.worktree_dir), "diff", self.base_branch],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        sha_proc = subprocess.run(
            ["git", "-C", str(self.worktree_dir), "rev-parse", "--short", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        sha = sha_proc.stdout.strip() or None
        return (diff_proc.stdout or "")[:_MAX_DIFF_CHARS], sha

    def close(self) -> None:
        try:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.source_repo_dir),
                    "worktree",
                    "remove",
                    "--force",
                    str(self.worktree_dir),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            if self.worktree_dir.exists():
                shutil.rmtree(self.worktree_dir, ignore_errors=True)

    def __enter__(self) -> Path:
        return self.enter()

    def __exit__(self, *_exc: object) -> None:
        self.close()


# ---------- 项目 Git 仓库 CRUD ----------


async def _require_project_visible(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await project_member_service.is_member(
        db, project_id, user_id
    ):
        raise_for_missing("project")
    return project


async def _require_project_manageable(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if await project_member_service.is_member(db, project_id, user_id):
            if await project_member_service.has_project_permission(
                db, project_id, user_id, "can_manage_context"
            ):
                return project
            raise AppError("FORBIDDEN", "仅项目创建者或授权协管成员可绑定 Git 仓库")
        raise_for_missing("project")
    return project


def _to_repo_out(row: ProjectGitRepo) -> ProjectGitRepoOut:
    out = ProjectGitRepoOut.model_validate(row)
    out.has_token = bool(row.token_ciphertext)
    return out


async def get_project_git_repo(
    db: AsyncSession, project_id: str, user_id: str
) -> ProjectGitRepoOut | None:
    await _require_project_visible(db, project_id, user_id)
    row = await db.scalar(
        select(ProjectGitRepo).where(ProjectGitRepo.project_id == project_id)
    )
    return _to_repo_out(row) if row is not None else None


async def get_project_git_repo_model(
    db: AsyncSession | Any, project_id: str | None
) -> ProjectGitRepo | None:
    if not project_id or not callable(getattr(db, "scalar", None)):
        return None
    return await db.scalar(
        select(ProjectGitRepo).where(
            ProjectGitRepo.project_id == project_id,
            ProjectGitRepo.enabled.is_(True),
        )
    )


async def upsert_project_git_repo(
    db: AsyncSession,
    project_id: str,
    user_id: str,
    payload: ProjectGitRepoUpsert,
) -> ProjectGitRepoOut:
    await _require_project_manageable(db, project_id, user_id)
    repo_url = await validate_git_repo_url(payload.repo_url)
    default_branch = _validate_branch_name(
        payload.default_branch, field_label="default_branch"
    )
    branch_prefix = _validate_branch_name(
        payload.branch_prefix, field_label="branch_prefix"
    )

    cipher = CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )
    enc: EncryptedCredential | None = None
    if payload.access_token and payload.access_token.strip():
        enc = cipher.encrypt(payload.access_token.strip())

    existing = await db.scalar(
        select(ProjectGitRepo).where(ProjectGitRepo.project_id == project_id)
    )
    if existing is not None:
        existing.provider = payload.provider
        existing.repo_url = repo_url
        existing.default_branch = default_branch
        existing.branch_prefix = branch_prefix
        existing.test_command = (payload.test_command or "").strip() or None
        existing.auto_create_worktree = payload.auto_create_worktree
        existing.enabled = payload.enabled
        if enc is not None:
            existing.token_ciphertext = enc.ciphertext
            existing.token_key_version = enc.key_version
        existing.updated_at = datetime.now(UTC)
        await db.flush()
        return _to_repo_out(existing)

    row = ProjectGitRepo(
        project_id=project_id,
        provider=payload.provider,
        repo_url=repo_url,
        default_branch=default_branch,
        branch_prefix=branch_prefix,
        test_command=(payload.test_command or "").strip() or None,
        token_ciphertext=enc.ciphertext if enc else None,
        token_key_version=enc.key_version if enc else None,
        auto_create_worktree=payload.auto_create_worktree,
        enabled=payload.enabled,
        created_by=user_id,
    )
    db.add(row)
    await db.flush()
    return _to_repo_out(row)


async def delete_project_git_repo(
    db: AsyncSession, project_id: str, user_id: str
) -> None:
    await _require_project_manageable(db, project_id, user_id)
    row = await db.scalar(
        select(ProjectGitRepo).where(ProjectGitRepo.project_id == project_id)
    )
    if row is None:
        raise_for_missing("git_repo")
    await db.delete(row)
    await db.flush()


# ---------- RunCodeChange 存储、评审与一键提 PR ----------


async def upsert_run_code_change(
    db: AsyncSession,
    *,
    run_id: str,
    project_id: str | None,
    runtime_type: str,
    repo_url: str | None,
    base_branch: str,
    head_branch: str,
    commit_sha: str | None,
    unified_diff: str,
    test_command: str | None = None,
    test_exit_code: int | None = None,
    test_output: str | None = None,
) -> RunCodeChange:
    capped_diff = (unified_diff or "")[:_MAX_DIFF_CHARS]
    files, stat = parse_unified_diff(capped_diff)
    existing = await db.scalar(
        select(RunCodeChange).where(RunCodeChange.run_id == run_id)
    )
    if existing is not None:
        existing.runtime_type = runtime_type
        existing.repo_url = repo_url
        existing.base_branch = base_branch
        existing.head_branch = head_branch
        existing.commit_sha = commit_sha
        existing.files_changed_json = files
        existing.diff_stat = stat
        existing.unified_diff = capped_diff
        existing.test_command = test_command
        existing.test_exit_code = test_exit_code
        existing.test_output = test_output
        existing.updated_at = datetime.now(UTC)
        await db.flush()
        return existing

    row = RunCodeChange(
        run_id=run_id,
        project_id=project_id,
        runtime_type=runtime_type,
        repo_url=repo_url,
        base_branch=base_branch,
        head_branch=head_branch,
        commit_sha=commit_sha,
        files_changed_json=files,
        diff_stat=stat,
        unified_diff=capped_diff,
        test_command=test_command,
        test_exit_code=test_exit_code,
        test_output=test_output,
        pr_status="none",
        review_status="pending",
    )
    db.add(row)
    await db.flush()
    return row


async def get_run_code_change(db: AsyncSession, run_id: str) -> RunCodeChange | None:
    return await db.scalar(select(RunCodeChange).where(RunCodeChange.run_id == run_id))


async def review_run_code_change(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    payload: CodeReviewIn,
) -> RunCodeChange:
    change = await get_run_code_change(db, run_id)
    if change is None:
        raise_for_missing("code_change")
    change.review_status = payload.decision
    change.review_comment = payload.comment.strip() or None
    change.reviewed_by = user_id
    change.reviewed_at = datetime.now(UTC)
    change.updated_at = datetime.now(UTC)
    await db.flush()
    return change


def _parse_repo_owner_name(repo_url: str) -> tuple[str, str, str]:
    """从 https://host/owner/repo(.git) 提取 `(scheme://host, owner, repo)`。"""
    parsed = urlparse(repo_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path.strip("/")
    path = path.removesuffix(".git")
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        raise AppError("INVALID_INPUT", f"无法从仓库 URL 解析 owner/repo: {repo_url}")
    return origin, "/".join(parts[:-1]), parts[-1]


def build_pr_api_request(
    *,
    provider: str,
    repo_url: str,
    token: str,
    base_branch: str,
    head_branch: str,
    title: str,
    body: str,
    draft: bool = False,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """按 Git 托管商构造标准创建 PR / MR 的 `(api_url, headers, json_payload)`。"""
    origin, owner, repo = _parse_repo_owner_name(repo_url)
    if provider == "github":
        api_base = (
            "https://api.github.com"
            if origin.rstrip("/") == "https://github.com"
            else f"{origin}/api/v3"
        )
        return (
            f"{api_base}/repos/{owner}/{repo}/pulls",
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            {
                "title": title,
                "body": body,
                "head": head_branch,
                "base": base_branch,
                "draft": draft,
            },
        )
    if provider == "gitlab":
        project_path = quote(f"{owner}/{repo}", safe="")
        return (
            f"{origin}/api/v4/projects/{project_path}/merge_requests",
            {"PRIVATE-TOKEN": token},
            {
                "source_branch": head_branch,
                "target_branch": base_branch,
                "title": f"Draft: {title}" if draft else title,
                "description": body,
            },
        )
    if provider == "gitea":
        return (
            f"{origin}/api/v1/repos/{owner}/{repo}/pulls",
            {"Authorization": f"token {token}"},
            {
                "title": f"WIP: {title}" if draft else title,
                "body": body,
                "head": head_branch,
                "base": base_branch,
            },
        )
    raise AppError(
        "INVALID_INPUT",
        f"当前仓库类型 `{provider}` 暂不支持自动调 API 创建 PR，请手动基于分支 `{head_branch}` 提交",
    )


async def create_pull_request_for_run(
    db: AsyncSession,
    *,
    run_id: str,
    payload: CreatePullRequestIn,
) -> RunCodeChange:
    """基于 RunCodeChange 与项目绑定的 Git 仓库一键发起 PR / MR。"""
    change = await get_run_code_change(db, run_id)
    if change is None:
        raise_for_missing("code_change")
    if not change.head_branch:
        raise AppError("INVALID_INPUT", "该代码变更缺少源分支信息，无法创建 PR")
    if not change.project_id:
        raise AppError("INVALID_INPUT", "该运行未关联项目，无法读取 Git 仓库配置")

    repo = await db.scalar(
        select(ProjectGitRepo).where(ProjectGitRepo.project_id == change.project_id)
    )
    if repo is None or not repo.enabled:
        raise_for_missing("git_repo")
    if not repo.token_ciphertext:
        raise AppError(
            "INVALID_INPUT",
            "项目 Git 仓库尚未配置访问令牌（PAT），请先在项目设置中补充",
        )

    cipher = CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )
    token = cipher.decrypt(
        EncryptedCredential(
            ciphertext=repo.token_ciphertext,
            key_version=repo.token_key_version or "v1",
        )
    )
    api_url, headers, body = build_pr_api_request(
        provider=repo.provider,
        repo_url=repo.repo_url,
        token=token,
        base_branch=change.base_branch or repo.default_branch,
        head_branch=change.head_branch,
        title=payload.title.strip(),
        body=payload.body.strip()
        or f"Automated PR created by Agent Workbench (Run `{run_id}`).\n\n{change.diff_stat}",
        draft=payload.draft,
    )
    pinned_url, pinned_addrs = await validate_and_pin_git_url(api_url)

    try:
        resp = await pinned_http_request(
            "POST",
            pinned_url,
            addresses=pinned_addrs,
            headers=headers,
            json_body=body,
            timeout=20.0,
            max_bytes=262_144,
        )
        if resp.status_code >= 400:
            err_text = resp.content.decode("utf-8", errors="replace")[:300]
            raise AppError(
                "BAD_GATEWAY",
                f"Git 平台创建 PR 失败（HTTP {resp.status_code}）：{err_text}",
            )
        data = json.loads(resp.content.decode("utf-8"))
        if not isinstance(data, dict):
            data = {}
    except AppError:
        raise
    except Exception as exc:
        raise AppError("BAD_GATEWAY", f"连接 Git 平台失败：{str(exc)[:200]}") from exc

    pr_url = str(data.get("html_url") or data.get("web_url") or data.get("url") or "")
    pr_number = data.get("number") or data.get("iid")

    change.pr_provider = repo.provider
    change.pr_number = int(pr_number) if pr_number is not None else None
    change.pr_url = pr_url or None
    change.pr_title = payload.title.strip()
    change.pr_status = "draft" if payload.draft else "open"
    change.updated_at = datetime.now(UTC)
    await db.flush()
    return change


# ---------- 051: Diff 行级内联批注、按批注续修与同项目并发文件冲突检测 ----------

MAX_INLINE_COMMENTS_PER_RUN = 50
CONFLICT_LOOKBACK_DAYS = 30
_CLOSED_PR_STATUSES = frozenset({"merged", "closed"})


def _normalize_repo_path(path: str) -> str:
    cleaned = (path or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def compute_file_overlap(
    files_a: list[dict[str, Any]],
    files_b: list[dict[str, Any]],
) -> list[str]:
    """计算两份代码变更的文件路径交集（规范化路径并按字母序返回）。"""
    set_a = {
        norm
        for item in (files_a or [])
        if isinstance(item, dict)
        and (norm := _normalize_repo_path(str(item.get("path") or "")))
    }
    set_b = {
        norm
        for item in (files_b or [])
        if isinstance(item, dict)
        and (norm := _normalize_repo_path(str(item.get("path") or "")))
    }
    return sorted(set_a & set_b)


async def add_inline_comment(
    db: AsyncSession,
    *,
    run_id: str,
    user_id: str,
    user_email: str | None,
    payload: DiffInlineCommentCreate,
) -> RunCodeChange:
    """在单次 Run 的代码 Diff 上追加一条行级内联批注（单次上限 50 条）。"""
    change = await get_run_code_change(db, run_id)
    if change is None:
        raise_for_missing("code_change")
    existing = list(change.inline_comments_json or [])
    if len(existing) >= MAX_INLINE_COMMENTS_PER_RUN:
        raise AppError(
            "INVALID_INPUT",
            f"单次代码变更最多支持 {MAX_INLINE_COMMENTS_PER_RUN} 条行级批注",
        )
    file_path = _normalize_repo_path(payload.file_path)
    body = payload.body.strip()
    if not file_path or not body:
        raise AppError("INVALID_INPUT", "文件路径与批注内容不能为空")

    new_comment = {
        "id": uuid.uuid4().hex[:12],
        "file_path": file_path,
        "line_number": int(payload.line_number),
        "side": payload.side,
        "line_content": (payload.line_content or "")[:500],
        "body": body,
        "resolved": False,
        "author_id": user_id,
        "author_email": user_email,
        "created_at": datetime.now(UTC).isoformat(),
    }
    change.inline_comments_json = [*existing, new_comment]
    change.updated_at = datetime.now(UTC)
    await db.flush()
    return change


async def update_inline_comment(
    db: AsyncSession,
    *,
    run_id: str,
    comment_id: str,
    payload: DiffInlineCommentPatch,
) -> RunCodeChange:
    """切换单条行级批注的已解决状态。"""
    change = await get_run_code_change(db, run_id)
    if change is None:
        raise_for_missing("code_change")
    existing = list(change.inline_comments_json or [])
    found = False
    updated_list: list[dict[str, Any]] = []
    for item in existing:
        if isinstance(item, dict) and str(item.get("id")) == comment_id:
            updated_list.append({**item, "resolved": bool(payload.resolved)})
            found = True
        else:
            updated_list.append(item)
    if not found:
        raise_for_missing("diff_comment")
    change.inline_comments_json = updated_list
    change.updated_at = datetime.now(UTC)
    await db.flush()
    return change


async def delete_inline_comment(
    db: AsyncSession,
    *,
    run_id: str,
    comment_id: str,
) -> RunCodeChange:
    """删除单条行级批注。"""
    change = await get_run_code_change(db, run_id)
    if change is None:
        raise_for_missing("code_change")
    existing = list(change.inline_comments_json or [])
    remaining = [
        item
        for item in existing
        if not (isinstance(item, dict) and str(item.get("id")) == comment_id)
    ]
    if len(remaining) == len(existing):
        raise_for_missing("diff_comment")
    change.inline_comments_json = remaining
    change.updated_at = datetime.now(UTC)
    await db.flush()
    return change


def build_review_followup_prompt(
    change: Any,
    *,
    extra_instruction: str = "",
) -> tuple[str, int]:
    """将未解决的行级批注按文件/行号分组拼装为结构化 Agent 续修指令。"""
    raw_comments = getattr(change, "inline_comments_json", None) or []
    unresolved = [
        c
        for c in raw_comments
        if isinstance(c, dict)
        and not bool(c.get("resolved", False))
        and str(c.get("body") or "").strip()
    ]
    extra = (extra_instruction or "").strip()
    if not unresolved and not extra:
        raise AppError(
            "INVALID_INPUT", "请先添加至少一条未解决的行级批注或填写补充修改意见"
        )

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in unresolved:
        fp = _normalize_repo_path(str(item.get("file_path") or "unknown"))
        grouped[fp].append(item)

    branch = getattr(change, "head_branch", "") or "working-tree"
    lines: list[str] = [
        f"请根据以下代码审查批注对分支 `{branch}` 进行精准修改，并在完成后重新验证测试："
    ]
    for fp in sorted(grouped.keys()):
        lines.append(f"\n### 文件：`{fp}`")
        items = sorted(grouped[fp], key=lambda x: int(x.get("line_number") or 0))
        for idx, item in enumerate(items, start=1):
            ln = int(item.get("line_number") or 0)
            snippet = str(item.get("line_content") or "").strip()
            body = str(item.get("body") or "").strip()
            header = f"{idx}. **L{ln}**"
            if snippet:
                header += f" (`{snippet[:120]}`)"
            lines.append(f"{header}：{body}")

    if extra:
        lines.append(f"\n### 总体补充要求\n{extra}")

    return "\n".join(lines).strip(), len(unresolved)


async def _load_active_project_changes(
    db: AsyncSession, project_id: str
) -> list[tuple[RunCodeChange, Run, Request | None]]:
    """查询项目内近 30 天未合并/未关闭的活跃代码变更及其关联 Run 与 Request。"""
    cutoff = datetime.now(UTC) - timedelta(days=CONFLICT_LOOKBACK_DAYS)
    stmt = (
        select(RunCodeChange, Run, Request)
        .join(Run, Run.id == RunCodeChange.run_id)
        .outerjoin(Request, Request.id == Run.request_id)
        .where(
            RunCodeChange.project_id == project_id,
            RunCodeChange.updated_at >= cutoff,
            RunCodeChange.pr_status.notin_(list(_CLOSED_PR_STATUSES)),
        )
        .order_by(RunCodeChange.updated_at.desc())
        .limit(100)
    )
    rows = (await db.execute(stmt)).all()
    return [(r[0], r[1], r[2]) for r in rows]


async def detect_run_code_conflicts(
    db: AsyncSession,
    *,
    run_id: str,
) -> RunCodeConflictReport:
    """检测当前 Run 与同项目内其他活跃未合入代码变更之间的修改文件重叠。"""
    change = await get_run_code_change(db, run_id)
    if change is None or not change.project_id or not change.files_changed_json:
        return RunCodeConflictReport(
            run_id=run_id,
            project_id=change.project_id if change else None,
            has_conflicts=False,
            total_overlapping_files=0,
            peers=[],
        )

    active_rows = await _load_active_project_changes(db, change.project_id)
    peers: list[FileConflictPeer] = []
    all_overlapping: set[str] = set()

    for other, other_run, other_req in active_rows:
        if other.run_id == run_id or not other.files_changed_json:
            continue
        overlap = compute_file_overlap(
            change.files_changed_json, other.files_changed_json
        )
        if not overlap:
            continue
        all_overlapping.update(overlap)
        peers.append(
            FileConflictPeer(
                run_id=other.run_id,
                request_id=other_run.request_id,
                request_title=other_req.title if other_req is not None else "",
                head_branch=other.head_branch or "",
                review_status=other.review_status,
                pr_status=other.pr_status,
                pr_url=other.pr_url,
                overlapping_files=overlap,
                updated_at=other.updated_at,
            )
        )

    return RunCodeConflictReport(
        run_id=run_id,
        project_id=change.project_id,
        has_conflicts=len(peers) > 0,
        total_overlapping_files=len(all_overlapping),
        peers=peers,
    )


async def detect_project_code_conflicts(
    db: AsyncSession,
    *,
    project_id: str,
    user_id: str,
) -> ProjectCodeConflictsOut:
    """项目视角查询全部活跃未合入分支之间的文件重叠冲突对。"""
    proj = await db.get(Project, project_id)
    if proj is None:
        raise_for_missing("project")
    if not await project_member_service.is_participant(db, project_id, user_id):
        raise_for_missing("project")

    active_rows = await _load_active_project_changes(db, project_id)
    with_files = [row for row in active_rows if row[0].files_changed_json]
    pairs: list[ProjectCodeConflictPair] = []
    for i in range(len(with_files)):
        ch_a, _, req_a = with_files[i]
        for j in range(i + 1, len(with_files)):
            ch_b, _, req_b = with_files[j]
            overlap = compute_file_overlap(
                ch_a.files_changed_json, ch_b.files_changed_json
            )
            if not overlap:
                continue
            pairs.append(
                ProjectCodeConflictPair(
                    run_a_id=ch_a.run_id,
                    run_a_branch=ch_a.head_branch or "",
                    run_a_title=req_a.title if req_a is not None else "",
                    run_b_id=ch_b.run_id,
                    run_b_branch=ch_b.head_branch or "",
                    run_b_title=req_b.title if req_b is not None else "",
                    overlapping_files=overlap,
                )
            )
    return ProjectCodeConflictsOut(
        project_id=project_id,
        active_branch_count=len(with_files),
        pairs=pairs,
    )
