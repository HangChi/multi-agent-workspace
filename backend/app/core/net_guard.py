"""出网目标守卫（017 起从 read_url 抽出，018 复用）。

两处共用同一套判定，避免「LLM 工具挡了内网，但用户配的 webhook 没挡」这种
最危险的分叉：
- `app/executors/read_url.py`（LLM 可控 URL，威胁等级最高）；
- `app/services/notification_channel_service.py`（用户配置的 webhook URL）。

判定分两步：
1. `normalize_http_url`：只接受 http/https，拒绝 `javascript:` 之类没有 `://` 的写法；
2. `resolve_public_hosts`：解析后**任一** IP 落在内网/保留段即拒绝。

为什么不只用字符串匹配：`127.0.0.1` / `0.0.0.0` / `[::1]` / `10.x` / `192.168.x` /
`169.254.169.254`（云元数据）/ 「外网域名解析到 127.0.0.1」——字符串写法挡不住最后一种。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

# 一次解析最多返回几个地址（域名可能同时有 A/AAAA 记录）。
MAX_CONNECT_ATTEMPTS = 2

BLOCKED_NETS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",  # CGNAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local / 云元数据
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",  # 组播
        "240.0.0.0/4",
        "::/128",  # IPv6 未指定地址（Linux 下可直通本机监听端口）
        "::1/128",
        "64:ff9b::/96",  # NAT64 转换段（可映射内网 IPv4）
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",  # IPv6 组播
    )
)

_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")


class NetGuardError(RuntimeError):
    """目标地址不允许（内网/保留段）或无法解析。"""


def _unwrap_embedded_ipv4(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """展开 IPv6 中内嵌的 IPv4（v4-mapped / 6to4 / Teredo / NAT64）。"""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        if ip.sixtofour is not None:
            return ip.sixtofour
        if ip.teredo is not None:
            return ip.teredo[1]
        if ip in _NAT64_NET:
            return ipaddress.IPv4Address(ip.packed[-4:])
    return ip


def is_blocked_ip(raw: str) -> bool:
    try:
        ip = _unwrap_embedded_ipv4(ipaddress.ip_address(raw.split("%", 1)[0]))
    except ValueError:
        return True  # 解析不出 IP 一律视为不安全
    if (
        ip.is_unspecified
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_reserved
        or not ip.is_global
    ):
        return True
    return any(ip in net for net in BLOCKED_NETS)


# 云元数据服务：能取到机器临时凭证，任何「允许内网」的开关都不该放开它。
METADATA_NETS = tuple(
    ipaddress.ip_network(net) for net in ("169.254.0.0/16", "fd00:ec2::254/128")
)


def is_metadata_address(raw: str) -> bool:
    try:
        ip = _unwrap_embedded_ipv4(ipaddress.ip_address(raw.split("%", 1)[0]))
    except ValueError:
        return False
    return any(ip in net for net in METADATA_NETS)


async def resolve_hosts(host: str) -> list[str]:
    """纯解析（不做公网判定），供「部署级允许私网」的调用方使用。"""
    if not host:
        raise NetGuardError("URL 缺少主机名")

    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass

    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except OSError as exc:
        raise NetGuardError(f"域名解析失败: {host}") from exc
    seen: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in seen:
            seen.append(address)
    if not seen:
        raise NetGuardError(f"域名解析失败: {host}")
    return seen


async def resolve_public_hosts(host: str) -> list[str]:
    """解析主机并按公网策略过滤，返回**可直接连接**的 IP 列表。

    返回的就是随后要连的地址：调用方不能再解析一次，否则校验与连接之间会出现
    DNS rebinding 窗口（第一次返回公网 IP 通过校验，第二次返回 127.0.0.1）。
    """
    resolved = await resolve_hosts(host)
    for raw_ip in resolved:
        if is_blocked_ip(raw_ip):
            raise NetGuardError(f"目标地址不允许访问（内网/保留地址）: {host}")
    # IPv4 优先：双栈环境里先试 A 记录，避免没有 IPv6 出口时白等一轮超时。
    return sorted(resolved, key=lambda value: ":" in value)[:MAX_CONNECT_ATTEMPTS]


async def validate_and_pin_url(
    raw_url: str, *, allow_private_hosts: bool = False
) -> tuple[str, list[str]]:
    """统一规范化 HTTP(S) URL 并解析返回可直接钉扎连接的 IP 列表（防 DNS Rebinding）。"""
    url = normalize_http_url(raw_url)
    host = urlparse(url).hostname or ""
    if allow_private_hosts:
        ips = await resolve_hosts(host)
        if any(is_metadata_address(ip) for ip in ips):
            raise NetGuardError("禁止访问云元数据地址")
        pinned = sorted(ips, key=lambda value: ":" in value)[:MAX_CONNECT_ATTEMPTS]
        return url, pinned
    pinned = await resolve_public_hosts(host)
    return url, pinned


def normalize_http_url(raw: str) -> str:
    """校验 scheme 并补全协议；失败抛 NetGuardError。

    注意不能只看 "://"：`javascript:alert(1)` 没有 "://"，若直接补 https
    就绕过了 scheme 检查。
    """
    url = (raw or "").strip()
    if not url:
        raise NetGuardError("URL 为空")

    if "://" in url:
        scheme = url.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            raise NetGuardError(f"仅支持 http/https，收到: {scheme or '空'}")
    else:
        head = url.split("/", 1)[0]
        if ":" in head:
            _, _, port = head.partition(":")
            if not port.isdigit():
                raise NetGuardError(f"仅支持 http/https，收到: {head.split(':', 1)[0]}")
        url = f"https://{url}"

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise NetGuardError(f"仅支持 http/https，收到: {parsed.scheme or '空'}")
    if parsed.username is not None or parsed.password is not None:
        raise NetGuardError("URL 不得包含用户名或密码凭据")
    if not parsed.hostname:
        raise NetGuardError("URL 缺少主机名")
    return url


def format_host_authority(parsed: Any) -> str:
    """构造原始域名的 Host 头（含显式端口，不含 userinfo）。"""
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{parsed.port}" if parsed.port else host


def build_pinned_connect_url(url: str, address: str) -> str:
    """将 URL 主机替换为已校验的 IP 地址，保留端口、路径与查询串以阻断 DNS Rebinding。"""
    parsed = urlparse(url)
    host = f"[{address}]" if ":" in address else address
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    return parsed._replace(netloc=netloc).geturl()


@dataclass(frozen=True)
class BoundedHttpResponse:
    status_code: int
    content: bytes
    headers: httpx.Headers


async def _stream_bounded(
    client: httpx.AsyncClient,
    method: str,
    target_url: str,
    *,
    headers: dict[str, str],
    content: bytes | None = None,
    json_body: Any = None,
    extensions: dict[str, Any] | None = None,
    max_bytes: int = 65_536,
) -> BoundedHttpResponse:
    req_kwargs: dict[str, Any] = {"headers": headers}
    if content is not None:
        req_kwargs["content"] = content
    elif json_body is not None:
        req_kwargs["json"] = json_body
    if extensions:
        req_kwargs["extensions"] = extensions

    async with client.stream(method, target_url, **req_kwargs) as resp:
        buf = bytearray()
        async for chunk in resp.aiter_bytes():
            remaining = max_bytes - len(buf)
            if remaining <= 0:
                break
            if len(chunk) >= remaining:
                buf.extend(chunk[:remaining])
                break
            buf.extend(chunk)
        return BoundedHttpResponse(
            status_code=resp.status_code,
            content=bytes(buf),
            headers=resp.headers,
        )


async def pinned_http_request(
    method: str,
    url: str,
    *,
    addresses: Sequence[str] | None = None,
    client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    json_body: Any = None,
    timeout: float = 10.0,
    max_bytes: int = 65_536,
) -> BoundedHttpResponse:
    """执行防 DNS Rebinding 且限制响应体内存上限（默认 64 KiB）的出站 HTTP 请求（S-03）。

    - 生产路径（`client is None`）：直连预校验通过的 `addresses`（设置原始 `Host` 与 `sni_hostname`），不触发二次 DNS 解析；
    - 单测路径（注入 `client`）：走注入的传输层并同样使用流式受界读取。
    """
    merged_headers = dict(headers or {})
    if client is not None:
        return await _stream_bounded(
            client,
            method,
            url,
            headers=merged_headers,
            content=content,
            json_body=json_body,
            max_bytes=max_bytes,
        )

    parsed = urlparse(url)
    host = parsed.hostname or ""
    pinned = list(addresses or [])[:MAX_CONNECT_ATTEMPTS]
    owns_client = httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        limits=httpx.Limits(max_keepalive_connections=0),
    )
    try:
        if not pinned:
            return await _stream_bounded(
                owns_client,
                method,
                url,
                headers=merged_headers,
                content=content,
                json_body=json_body,
                max_bytes=max_bytes,
            )

        req_headers = {"Host": format_host_authority(parsed), **merged_headers}
        extensions = (
            {"sni_hostname": host} if parsed.scheme == "https" and host else None
        )
        last_exc: Exception | None = None
        for addr in pinned:
            try:
                return await _stream_bounded(
                    owns_client,
                    method,
                    build_pinned_connect_url(url, addr),
                    headers=req_headers,
                    content=content,
                    json_body=json_body,
                    extensions=extensions,
                    max_bytes=max_bytes,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        raise NetGuardError(f"没有可连接的目标地址: {host}")
    finally:
        await owns_client.aclose()
