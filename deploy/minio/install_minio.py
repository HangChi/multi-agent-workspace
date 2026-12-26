#!/usr/bin/env python3
"""下载并校验官方 MinIO 发行版二进制。

为什么不用 `minio/minio` 镜像：Docker Hub 上的该仓库已不可拉取
（实测 `pull access denied ... repository does not exist`）。本地 `up -d`
能跑只是因为镜像还在本地缓存里，换一台新机器就会卡在拉取阶段。

因此这里直接从 GitHub Release 下载**不可变**制品，并用发布页给出的
SHA-256 完整校验 —— 校验失败直接让构建失败，不做任何降级回退：

- https://github.com/minio/minio/releases/tag/RELEASE.2025-09-07T16-13-09Z
- https://api.github.com/repos/minio/minio/releases/tags/RELEASE.2025-09-07T16-13-09Z

许可证（AGPL-3.0）随二进制一起落到 /usr/share/licenses/minio/LICENSE。
"""

import hashlib
import os
import pathlib
import platform
import random
import time
import urllib.error
import urllib.request

# 版本与校验和必须与发布页一致；升级时三处同改（release + 两个 digest + license commit）。
RELEASE = "RELEASE.2025-09-07T16-13-09Z"
LICENSE_COMMIT = "07c3a429bfed433e49018cb0f78a52145d4bedeb"
DIGESTS = {
    "amd64": "7c5bd8512c6e966455b1d198209358b2d191c77a83ab377c4073281065fb855f",
    "arm64": "5c83cd2cf151717ba0243f73e1c7802ff36e272b67144bdd7f1f7d684fd6f03d",
}
LICENSE_DIGEST = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
MAX_BYTES = 150_000_000

_ASSETS = (
    (
        (
            f"https://github.com/minio/minio/releases/download/{RELEASE}/minio.linux-{{arch}}.{RELEASE}",
        ),
        "/usr/local/bin/minio",
    ),
    (
        (
            f"https://raw.githubusercontent.com/minio/minio/{LICENSE_COMMIT}/LICENSE",
            f"https://github.com/minio/minio/raw/{LICENSE_COMMIT}/LICENSE",
        ),
        "/usr/share/licenses/minio/LICENSE",
    ),
)

_RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 6


def build_arch() -> str:
    """构建目标架构（Docker 的 TARGETARCH）；本地直跑时按机器推断。"""
    arch = os.environ.get("TARGETARCH") or ""
    if not arch:
        arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    if arch not in DIGESTS:
        raise SystemExit(f"unsupported build arch: {arch}")
    return arch


def fetch(urls: tuple[str, ...], expected_sha256: str) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(_MAX_ATTEMPTS):
        url = urls[attempt % len(urls)]
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "agent-workbench-minio-installer/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise SystemExit(f"asset too large: {url}")
            actual = hashlib.sha256(data).hexdigest()
            if actual != expected_sha256:
                raise SystemExit(f"checksum mismatch for {url}: {actual}")
            return data
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in _RETRYABLE_HTTP_CODES or attempt == _MAX_ATTEMPTS - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_exc = exc
            if attempt == _MAX_ATTEMPTS - 1:
                raise
        delay = min(1.5 * (2**attempt), 20.0) + random.uniform(0.0, 0.5)
        print(
            f"transient error fetching {url} ({last_exc}); retrying in {delay:.1f}s "
            f"(attempt {attempt + 1}/{_MAX_ATTEMPTS})",
            flush=True,
        )
        time.sleep(delay)
    raise SystemExit(f"failed to fetch MinIO asset after {_MAX_ATTEMPTS} attempts: {last_exc}")


def main() -> None:
    arch = build_arch()
    for templates, target in _ASSETS:
        urls = tuple(
            tpl.format(arch=arch) if "{arch}" in tpl else tpl for tpl in templates
        )
        expected = DIGESTS[arch] if urls[0].endswith(f".{RELEASE}") else LICENSE_DIGEST
        data = fetch(urls, expected)
        path = pathlib.Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if target == "/usr/local/bin/minio":
            path.chmod(0o755)
    print(f"minio {RELEASE} installed for {arch}")


if __name__ == "__main__":
    main()
