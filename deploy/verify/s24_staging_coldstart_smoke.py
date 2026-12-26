"""隔离预发栈 / 远端目标主机空库冷启动与部署验收脚本（042）。

闭合 `028-deploy-smoke` 的遗留缺口：
1. 官方 Caddy v2 镜像校验 `deploy/Caddyfile` 语法与反代配置；
2. 在隔离预发栈（默认 `-p aw-stage`，独立端口 `18080/25432/26379/19000`，绝不触碰 `-p aw` 开发卷或宿主机 5432）
   执行真正的 **空库冷启动**（`down -v` → `up -d --build`）；
3. 直接在 `<prefix>-api` 容器内执行 `python scripts/bootstrap.py` 与 `python scripts/seed_agent_templates.py`
   （验证生产目标机无需宿主机 Python 环境即可完成首管理员、邀请码与内置 Agent 模板自引导）；
4. 核验 `/api/v1/health`、`/api/v1/health/ready`、`/api/v1/client-config`、`alembic current == head`、
   Celery Worker 任务注册（`execute_run` / `deliver_notification` / `auto_start_request`）；
5. 跑通 039 组织治理与项目排期 API 冒烟 + 既有三条核心业务验收（`s15_project_roles.py` /
   `s22_invite_requests.py` / `s14_notification_webhook.py`）；
6. 支持 `--ssh user@host --base https://your-domain.com` 直接验收远端物理/云主机。

用法：
  # 本机隔离预发栈空库冷启动验收
  backend/.venv/bin/python deploy/verify/s24_staging_coldstart_smoke.py --cold-start

  # 远端目标服务器验收（无需 --cold-start 删卷）
  backend/.venv/bin/python deploy/verify/s24_staging_coldstart_smoke.py \
      --base https://staging.example.com --ssh ubuntu@staging.example.com --prefix aw
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = ROOT / "deploy/docker-compose.yml"
STAGING_ENV_TEMPLATE = ROOT / "deploy/.env.staging.example"


@dataclass
class Result:
    name: str
    ok: bool
    detail: str = ""

    def line(self) -> str:
        return f"{'✅' if self.ok else '❌'} {self.name} — {self.detail}"


def _run(
    cmd: list[str], *, timeout: int = 900, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=env,
    )


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _docker_cmd(ssh_target: str, inner_args: list[str]) -> list[str]:
    if not ssh_target:
        return ["docker", *inner_args]
    quoted = " ".join(shlex.quote(arg) for arg in ["docker", *inner_args])
    return ["ssh", "-o", "BatchMode=yes", ssh_target, quoted]


def validate_caddyfile() -> Result:
    proc = _run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{ROOT / 'deploy/Caddyfile'}:/etc/caddy/Caddyfile:ro",
            "caddy:2-alpine",
            "caddy",
            "validate",
            "--config",
            "/etc/caddy/Caddyfile",
        ],
        timeout=180,
    )
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    ok = proc.returncode == 0 and "Valid configuration" in out
    tail = out.splitlines()[-1] if out else f"rc={proc.returncode}"
    return Result("C0 Caddyfile 官方语法校验", ok, tail[:160])


def verify_org_and_schedule_smoke(
    base: str, admin_email: str, admin_password: str, invite: str
) -> Result:
    """验证 039 组织架构治理、项目排期与内置模板种子在全新空库上的可用性。"""
    api = f"{base.rstrip('/')}/api/v1"
    suffix = uuid.uuid4().hex[:6]
    with httpx.Client(timeout=30.0, trust_env=not _is_loopback(base)) as client:
        login = client.post(
            f"{api}/auth/login",
            json={"email": admin_email, "password": admin_password},
        )
        if login.status_code != 200:
            return Result(
                "C6 空库模板/组织治理/项目排期冒烟",
                False,
                f"admin login={login.status_code}",
            )
        admin_headers = {"Authorization": f"Bearer {login.json()['tokens']['access']}"}

        # 1) 验证内置模板种子已落库（4 个内置模板）
        tpl_resp = client.get(f"{api}/agent-templates", headers=admin_headers)
        tpl_items = (
            tpl_resp.json().get("items", []) if tpl_resp.status_code == 200 else []
        )
        builtin_count = sum(1 for item in tpl_items if item.get("is_builtin"))
        if builtin_count < 4:
            return Result(
                "C6 空库模板/组织治理/项目排期冒烟",
                False,
                f"builtin_templates={builtin_count} (<4)",
            )

        # 2) 创建开启 isolated 隔离模式的部门
        dept_resp = client.post(
            f"{api}/departments",
            headers=admin_headers,
            json={
                "name": f"预发隔离部-{suffix}",
                "assign_scope": "self",
                "isolation_mode": "isolated",
            },
        )
        if (
            dept_resp.status_code != 201
            or dept_resp.json().get("isolation_mode") != "isolated"
        ):
            return Result(
                "C6 空库模板/组织治理/项目排期冒烟",
                False,
                f"dept={dept_resp.status_code} {dept_resp.text[:100]}",
            )

        # 3) 创建项目与带预估工时的需求，核验关键路径排期甘特计算
        proj_resp = client.post(
            f"{api}/projects",
            headers=admin_headers,
            json={"name": f"预发冷启动项目-{suffix}", "description": "042 cold-start"},
        )
        if proj_resp.status_code != 201:
            return Result(
                "C6 空库模板/组织治理/项目排期冒烟",
                False,
                f"project={proj_resp.status_code}",
            )
        project_id = proj_resp.json()["id"]
        req_resp = client.post(
            f"{api}/requests",
            headers=admin_headers,
            json={
                "title": f"预发上线核心需求-{suffix}",
                "project_id": project_id,
                "estimated_hours": 16.0,
            },
        )
        if req_resp.status_code != 201:
            return Result(
                "C6 空库模板/组织治理/项目排期冒烟",
                False,
                f"request={req_resp.status_code} {req_resp.text[:100]}",
            )
        sched_resp = client.get(
            f"{api}/projects/{project_id}/schedule",
            headers=admin_headers,
        )
        if (
            sched_resp.status_code != 200
            or sched_resp.json().get("critical_path_hours") != 16.0
        ):
            return Result(
                "C6 空库模板/组织治理/项目排期冒烟",
                False,
                f"schedule={sched_resp.status_code} {sched_resp.text[:100]}",
            )

    return Result(
        "C6 空库模板/组织治理/项目排期冒烟",
        True,
        f"builtins={builtin_count}, isolated_dept=ok, cpm_hours=16.0",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="042 隔离预发栈空库冷启动与目标机验收")
    parser.add_argument("--project", default="aw-stage")
    parser.add_argument("--prefix", default="aw-stage")
    parser.add_argument("--env-file", default="")
    parser.add_argument("--base", default="http://127.0.0.1:18080")
    parser.add_argument("--ssh", default="", help="可选：远端目标机 SSH 地址 user@host")
    parser.add_argument("--invite", default="STAGE-VERIFY-MEMBER-2026")
    parser.add_argument("--admin-email", default="stage-admin@example.com")
    parser.add_argument("--admin-password", default="StageAdminPass123!")
    parser.add_argument(
        "--cold-start",
        action="store_true",
        help="先执行 down -v 清空隔离预发卷再从零构建启动（默认拒绝 project=aw）",
    )
    parser.add_argument(
        "--allow-dev-wipe",
        action="store_true",
        help="显式允许对 project=aw 执行破坏性 down -v",
    )
    parser.add_argument(
        "--skip-caddy",
        action="store_true",
        help="跳过本机 Caddyfile 语法校验",
    )
    args = parser.parse_args()

    if args.cold_start and args.project == "aw" and not args.allow_dev_wipe:
        print(
            "拒绝执行：--cold-start 会执行 `down -v` 删卷，禁止默认作用于开发栈 project=aw！请使用 --project aw-stage。",
            file=sys.stderr,
        )
        return 2

    results: list[Result] = []
    if not args.skip_caddy:
        results.append(validate_caddyfile())

    temp_env_path: Path | None = None
    env_file = Path(args.env_file) if args.env_file else None
    if env_file is None and not args.ssh:
        tmp_fd, tmp_name = tempfile.mkstemp(prefix="aw-stage-", suffix=".env")
        os.close(tmp_fd)
        temp_env_path = Path(tmp_name)
        shutil.copyfile(STAGING_ENV_TEMPLATE, temp_env_path)
        env_file = temp_env_path

    try:
        if args.cold_start and not args.ssh:
            assert env_file is not None
            compose_base = [
                "docker",
                "compose",
                "-p",
                args.project,
                "--env-file",
                str(env_file),
                "-f",
                str(COMPOSE_FILE),
                "--profile",
                "mock",
            ]
            down = _run([*compose_base, "down", "-v", "--remove-orphans"], timeout=180)
            # 基础依赖镜像（固定版本二进制与 dnsmasq）仅在目标主机尚未构建时按需构建，
            # 应用镜像（api / frontend）每次按当前代码构建，避免 compose build 顺带重拉 110MB MinIO 发行版
            infra_ok = True
            infra_err = ""
            for img_tag, ctx_dir in (
                ("aw-minio:RELEASE.2025-09-07T16-13-09Z", ROOT / "deploy/minio"),
                ("aw-dns-proxy:1", ROOT / "deploy/dns-proxy"),
            ):
                if _run(["docker", "image", "inspect", img_tag], timeout=15).returncode != 0:
                    b_inf = _run(["docker", "build", "-t", img_tag, str(ctx_dir)], timeout=600)
                    if b_inf.returncode != 0:
                        infra_ok = False
                        infra_err = (b_inf.stderr or b_inf.stdout).strip()[-200:]
                        break
            api_img = f"{args.prefix}-api"
            fe_img = f"{args.prefix}-frontend"
            build_api = _run(
                ["docker", "build", "-t", api_img, str(ROOT / "backend")], timeout=600
            )
            build_fe = _run(
                ["docker", "build", "-t", fe_img, str(ROOT / "frontend")], timeout=600
            )
            up = _run([*compose_base, "up", "-d", "--no-build"], timeout=300)
            cold_ok = (
                down.returncode == 0
                and infra_ok
                and build_api.returncode == 0
                and build_fe.returncode == 0
                and up.returncode == 0
            )
            detail = (
                "down -v && build (api+frontend) && up -d 成功"
                if cold_ok
                else (
                    (
                        infra_err
                        or build_api.stderr
                        or build_fe.stderr
                        or up.stderr
                        or up.stdout
                        or down.stderr
                    ).strip()[-200:]
                )
            )
            results.append(
                Result(
                    f"C1 隔离预发栈 ({args.project}) 空库冷启动",
                    cold_ok,
                    detail,
                )
            )
            if not cold_ok:
                for item in results:
                    print(item.line())
                return 1

        # C2: 健康与就绪探针 + client-config
        deadline = time.monotonic() + 150
        health_code = 0
        ready_code = 0
        cfg_code = 0
        with httpx.Client(
            timeout=3.0, trust_env=not _is_loopback(args.base)
        ) as probe_client:
            while time.monotonic() < deadline:
                try:
                    health_code = probe_client.get(
                        f"{args.base}/api/v1/health"
                    ).status_code
                    ready_code = probe_client.get(
                        f"{args.base}/api/v1/health/ready"
                    ).status_code
                    cfg_code = probe_client.get(
                        f"{args.base}/api/v1/client-config"
                    ).status_code
                    if (
                        health_code == 200
                        and ready_code == 200
                        and cfg_code == 200
                    ):
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(2)
        results.append(
            Result(
                "C2 /health + /health/ready + /client-config 就绪",
                health_code == 200 and ready_code == 200 and cfg_code == 200,
                f"health={health_code}, ready={ready_code}, client_config={cfg_code}",
            )
        )

        api_container = f"{args.prefix}-api"
        worker_container = f"{args.prefix}-worker"

        # C3: 迁移版本与 head 一致
        current = _run(
            _docker_cmd(args.ssh, ["exec", api_container, "alembic", "current"]),
            timeout=60,
        )
        lines = (current.stdout or "").strip().splitlines()
        revision = lines[-1].split()[0] if lines else ""
        has_head = "head" in (current.stdout or "")
        results.append(
            Result(
                "C3 空库 Alembic 迁移已达最新 head",
                current.returncode == 0 and has_head,
                revision or (current.stderr or "")[:120],
            )
        )

        # C4: 容器内原生 bootstrap + seed_agent_templates（无需宿主机 Python）
        boot = _run(
            _docker_cmd(
                args.ssh,
                [
                    "exec",
                    api_container,
                    "python",
                    "scripts/bootstrap.py",
                    "--email",
                    args.admin_email,
                    "--password",
                    args.admin_password,
                    "--invite-code",
                    args.invite,
                    "--invite-role",
                    "member",
                    "--invite-max-uses",
                    "200",
                ],
            ),
            timeout=60,
        )
        seed = _run(
            _docker_cmd(
                args.ssh,
                ["exec", api_container, "python", "scripts/seed_agent_templates.py"],
            ),
            timeout=60,
        )
        results.append(
            Result(
                "C4 容器内 bootstrap 与内置模板种子自引导",
                boot.returncode == 0 and seed.returncode == 0,
                f"bootstrap_rc={boot.returncode}, seed_rc={seed.returncode}",
            )
        )

        # C5: Celery Worker 关键任务注册核验
        deadline_worker = time.monotonic() + 60
        missing: list[str] = [
            "execute_run",
            "deliver_notification",
            "auto_start_request",
        ]
        while time.monotonic() < deadline_worker:
            inspect = _run(
                _docker_cmd(
                    args.ssh,
                    [
                        "exec",
                        worker_container,
                        "celery",
                        "-A",
                        "app.tasks.celery_app",
                        "inspect",
                        "registered",
                    ],
                ),
                timeout=45,
            )
            registered = (inspect.stdout or "") + (inspect.stderr or "")
            missing = [
                task
                for task in (
                    "execute_run",
                    "deliver_notification",
                    "auto_start_request",
                )
                if task not in registered
            ]
            if not missing:
                break
            time.sleep(3)
        results.append(
            Result(
                "C5 Celery Worker 关键任务注册齐全",
                not missing,
                f"missing={missing or '无'}",
            )
        )

        # C6: 039 组织治理 + 排期 + 内置模板冒烟
        results.append(
            verify_org_and_schedule_smoke(
                args.base, args.admin_email, args.admin_password, args.invite
            )
        )

        # C7 ~ C9: 三条既有端到端验收脚本重跑
        py_bin = str(ROOT / "backend/.venv/bin/python")
        sub_env = dict(os.environ)
        if _is_loopback(args.base):
            existing_no_proxy = sub_env.get("NO_PROXY") or sub_env.get("no_proxy") or ""
            merged_no_proxy = ",".join(
                filter(None, [existing_no_proxy, "127.0.0.1,localhost,::1"])
            )
            sub_env["NO_PROXY"] = merged_no_proxy
            sub_env["no_proxy"] = merged_no_proxy
        for label, script, extra in (
            ("C7 s15 项目成员角色验收", "s15_project_roles.py", []),
            (
                "C8 s22 邀请码审批验收",
                "s22_invite_requests.py",
                [
                    "--admin-email",
                    args.admin_email,
                    "--admin-password",
                    args.admin_password,
                ],
            ),
            ("C9 s14 外部通知投递验收", "s14_notification_webhook.py", []),
        ):
            proc = _run(
                [
                    py_bin,
                    str(ROOT / "deploy/verify" / script),
                    "--base",
                    args.base,
                    "--invite",
                    args.invite,
                    *extra,
                ],
                timeout=180,
                env=sub_env,
            )
            tail = (
                proc.stdout or proc.stderr or ""
            ).strip().splitlines()[-1:] or [""]
            results.append(Result(label, proc.returncode == 0, tail[0][:160]))

        print()
        for item in results:
            print(item.line())
        failed = [item for item in results if not item.ok]
        print(
            f"\n合计 {len(results)} 项：{len(results) - len(failed)} 通过 / {len(failed)} 失败"
        )
        return 1 if failed else 0
    finally:
        if temp_env_path is not None and temp_env_path.exists():
            temp_env_path.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
