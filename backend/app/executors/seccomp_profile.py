"""沙箱容器细粒度系统调用过滤（seccomp）与可选 GPU / 运行时构造器（038）。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import docker.types

# 显式封禁 54 个高危内核提权、挂载、调试追踪、命名空间切换、密钥环与 io_uring 系统调用。
# 在 x86_64 与 arm64 双架构（含 macOS Docker Desktop Linux VM）下通用且不破坏 Python/Bash/Chromium 正常用户态运行。
BLOCKED_SYSCALLS: tuple[str, ...] = (
    "acct",
    "add_key",
    "bpf",
    "clock_adjtime",
    "clock_settime",
    "create_module",
    "delete_module",
    "finit_module",
    "get_kernel_syms",
    "init_module",
    "io_uring_enter",
    "io_uring_register",
    "io_uring_setup",
    "ioperm",
    "iopl",
    "kcmp",
    "kexec_file_load",
    "kexec_load",
    "keyctl",
    "lookup_dcookie",
    "mount",
    "move_pages",
    "name_to_handle_at",
    "nfsservctl",
    "open_by_handle_at",
    "perf_event_open",
    "personality",
    "pivot_root",
    "process_vm_readv",
    "process_vm_writev",
    "ptrace",
    "query_module",
    "quotactl",
    "reboot",
    "request_key",
    "setns",
    "settimeofday",
    "stime",
    "swapoff",
    "swapon",
    "sysfs",
    "umount",
    "umount2",
    "unshare",
    "uselib",
    "userfaultfd",
    "ustat",
    "vm86",
    "vm86old",
)


@lru_cache(maxsize=4)
def seccomp_profile_json(mode: str = "builtin") -> str | None:
    """按配置模式返回紧凑单行 seccomp JSON；`unconfined` 返回 None。"""
    cleaned = (mode or "builtin").strip()
    if cleaned.lower() == "unconfined":
        return None
    if cleaned.lower() == "builtin":
        profile = {
            "defaultAction": "SCMP_ACT_ALLOW",
            "syscalls": [
                {
                    "names": list(BLOCKED_SYSCALLS),
                    "action": "SCMP_ACT_ERRNO",
                    "errnoRet": 1,
                }
            ],
        }
        return json.dumps(profile, separators=(",", ":"))

    raw_text = Path(cleaned).read_text(encoding="utf-8")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict) or "defaultAction" not in parsed:
        raise ValueError(f"非法 seccomp 配置文件：{cleaned}")
    return json.dumps(parsed, separators=(",", ":"))


def build_security_opts(seccomp_mode: str = "builtin") -> list[str]:
    """构造沙箱容器 `security_opt` 列表（始终包含 `no-new-privileges`）。"""
    opts = ["no-new-privileges"]
    profile_str = seccomp_profile_json(seccomp_mode)
    if profile_str:
        opts.append(f"seccomp={profile_str}")
    return opts


def build_gpu_device_requests(
    enabled: bool, raw_devices: str = "all"
) -> list[docker.types.DeviceRequest]:
    """构造受控 GPU 透传请求（仅在 SBX_GPU_ENABLED=true 时返回非空列表）。"""
    if not enabled:
        return []
    cleaned = (raw_devices or "all").strip()
    if not cleaned or cleaned.lower() == "all":
        return [docker.types.DeviceRequest(count=-1, capabilities=[["gpu"]])]
    device_ids = [d.strip() for d in cleaned.split(",") if d.strip()]
    return [docker.types.DeviceRequest(device_ids=device_ids, capabilities=[["gpu"]])]
