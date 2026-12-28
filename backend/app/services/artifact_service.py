"""制品/附件服务：MinIO 客户端 + 预签名 URL + 服务端直传。

两条上传路径，用途不同：
- **POST Policy**（`presign_upload`）：附件，客户端直传对象存储，不经应用服务器。
  用 policy 而非预签名 PUT，是因为只有 policy 能把大小上限交给存储端强制。
- **服务端直传**（`put_bytes`）：沙箱产出，Worker 侧读取容器归档后写入，
  同时算 sha256——客户端不可信，指纹必须由服务端计算

下载侧仍是预签名 GET（`presign_get`）。它把 Host 签进签名里，因此无法像
上传那样事后替换成对外地址——见该函数注释里的已知限制。

对齐 contracts/api.md 附件部分与 data-model.md 的 R-05 决策。
"""

import asyncio
import base64
import hashlib
import io
import logging
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, BinaryIO, cast
from urllib.parse import unquote, urlparse

from minio import Minio
from minio.datatypes import Part, PostPolicy
from minio.error import S3Error

from app.api.errors import AppError
from app.core.config import settings
from app.models.request import Request
from app.schemas.request import (
    AttachmentMeta,
    AttachmentPreviewOut,
    AttachmentUploadOut,
    MultipartPartUrlOut,
    MultipartUploadedPartOut,
    MultipartUploadInitOut,
)
from app.services.document_parser import (
    extract_document_detail,
    format_extract_error,
)

# 预签名有效期
_PUT_EXPIRY = timedelta(minutes=15)
_GET_EXPIRY = timedelta(hours=1)


def parse_minio_endpoint(raw_endpoint: str, default_secure: bool) -> tuple[str, bool]:
    """解析 MinIO endpoint（支持裸 `host:port` 或完整 `http(s)://host[:port]`，O-05）。"""
    cleaned = (raw_endpoint or "").strip()
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        return (parsed.netloc or parsed.path).rstrip(
            "/"
        ), parsed.scheme.lower() == "https"
    return cleaned.rstrip("/"), default_secure


@lru_cache(maxsize=1)
def _minio_client() -> Minio:
    """懒创建并复用进程级内部 MinIO 客户端（避免每次调用重建 urllib3 连接池）。"""
    host, secure = parse_minio_endpoint(settings.minio_endpoint, settings.minio_secure)
    return Minio(
        host,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=secure,
    )


@lru_cache(maxsize=4)
def _public_presign_minio_client(
    endpoint: str, access_key: str, secret_key: str, secure: bool
) -> Minio:
    """专用于离线生成对外预签名下载 URL 的 MinIO 客户端（O-05）。

    显式指定 `region="us-east-1"` 后，`presigned_get_object` 全程在本地 CPU 完成 S3 V4
    HMAC-SHA256 签名（将对外 `Host` 签入 `X-Amz-SignedHeaders`），无需在容器内连接外部公网域名。
    """
    return Minio(
        endpoint,
        access_key=access_key,
        secret_key=secret_key,
        secure=secure,
        region="us-east-1",
    )


# bucket 存在性只探测一次：原先每次预签名都 HEAD 一次，而预签名本身是纯本地
# 计算 —— 一个「对象存储还在不在」的探针被放进了每个下载请求的关键路径。
_bucket_ready = False


def _ensure_bucket() -> None:
    """确保 bucket 存在（幂等，进程内只探测一次）。"""
    global _bucket_ready
    if _bucket_ready:
        return
    client = _minio_client()
    if not client.bucket_exists(settings.minio_bucket):
        client.make_bucket(settings.minio_bucket)
    _bucket_ready = True


def reset_bucket_probe() -> None:
    """重置 bucket 探测标记与客户端缓存（测试用：换掉配置或假客户端后重新探测）。"""
    global _bucket_ready
    _bucket_ready = False
    if hasattr(_minio_client, "cache_clear"):
        _minio_client.cache_clear()
    if hasattr(_public_presign_minio_client, "cache_clear"):
        _public_presign_minio_client.cache_clear()


def validate_attachment(*, filename: str, size: int, mime_type: str) -> None:
    """大小（≤20MB）与 mime 白名单校验，失败抛 400 INVALID_INPUT。"""
    if not filename or not filename.strip():
        raise AppError("INVALID_INPUT", "文件名不能为空")
    max_bytes = settings.max_attachment_size_mb * 1024 * 1024
    if size <= 0 or size > max_bytes:
        raise AppError(
            "INVALID_INPUT",
            f"附件大小需在 1B ~ {settings.max_attachment_size_mb}MB 之间",
        )
    if mime_type not in settings.allowed_attachment_type_list:
        raise AppError("INVALID_INPUT", f"不支持的文件类型: {mime_type}")


def validate_multipart_attachment(*, filename: str, size: int, mime_type: str) -> None:
    """分片大文件（默认 ≤200MB）大小与 MIME 白名单校验（038）。"""
    if not filename or not filename.strip():
        raise AppError("INVALID_INPUT", "文件名不能为空")
    max_bytes = settings.max_multipart_attachment_size_mb * 1024 * 1024
    if size <= 0 or size > max_bytes:
        raise AppError(
            "INVALID_INPUT",
            f"分片附件大小需在 1B ~ {settings.max_multipart_attachment_size_mb}MB 之间",
        )
    if mime_type not in settings.allowed_attachment_type_list:
        raise AppError("INVALID_INPUT", f"不支持的文件类型: {mime_type}")


def assert_request_attachment_key(request_id: str, key: str) -> str:
    """强制校验对象键归属当前需求前缀，阻断跨需求或跨前缀越权操作（038）。"""
    cleaned = (key or "").strip()
    expected_prefix = f"attachments/{request_id}/"
    if not cleaned.startswith(expected_prefix) or ".." in cleaned.split("/"):
        raise AppError("INVALID_INPUT", "非法的附件对象键（与当前需求不匹配）")
    return cleaned


def _presign_part_put_url(key: str, upload_id: str, part_number: int) -> str:
    public_raw = (settings.minio_public_endpoint or "").strip()
    internal_host, internal_secure = parse_minio_endpoint(
        settings.minio_endpoint, settings.minio_secure
    )
    query_params: dict[str, str | list[str] | tuple[str]] = {
        "uploadId": upload_id,
        "partNumber": str(part_number),
    }
    if public_raw:
        pub_host, pub_secure = parse_minio_endpoint(public_raw, settings.minio_secure)
        if (pub_host, pub_secure) != (internal_host, internal_secure):
            signer = _public_presign_minio_client(
                pub_host,
                settings.minio_access_key,
                settings.minio_secret_key,
                pub_secure,
            )
            return signer.get_presigned_url(
                "PUT",
                settings.minio_bucket,
                key,
                expires=_PUT_EXPIRY,
                extra_query_params=query_params,
            )
    return _minio_client().get_presigned_url(
        "PUT",
        settings.minio_bucket,
        key,
        expires=_PUT_EXPIRY,
        extra_query_params=query_params,
    )


def init_multipart_upload(
    request_id: str,
    *,
    filename: str,
    size: int,
    mime_type: str,
    upload_id: str | None = None,
    key: str | None = None,
) -> MultipartUploadInitOut:
    """初始化或恢复大文件 S3 分片上传会话（038）。"""
    validate_multipart_attachment(filename=filename, size=size, mime_type=mime_type)
    _ensure_bucket()
    client = _minio_client()

    chunk_bytes = settings.multipart_chunk_size_mb * 1024 * 1024
    total_parts = max(1, (size + chunk_bytes - 1) // chunk_bytes)
    if total_parts > 10000:
        raise AppError("INVALID_INPUT", "分片总数超出 S3 10000 片上限")

    uploaded_by_no: dict[int, str] = {}
    if upload_id and key:
        resolved_key = assert_request_attachment_key(request_id, key)
        resolved_uid = upload_id.strip()
        try:
            listed = client._list_parts(
                settings.minio_bucket, resolved_key, resolved_uid
            )
            for part_item in getattr(listed, "parts", None) or []:
                pno = int(part_item.part_number)
                etag = str(part_item.etag or "").strip('"')
                if 1 <= pno <= total_parts and etag:
                    uploaded_by_no[pno] = etag
        except S3Error:
            # 旧 uploadId 已过期或被中止时回退新建会话
            resolved_key = build_object_key(request_id, filename)
            resolved_uid = client._create_multipart_upload(
                settings.minio_bucket, resolved_key, {"Content-Type": mime_type}
            )
    else:
        resolved_key = build_object_key(request_id, filename)
        resolved_uid = client._create_multipart_upload(
            settings.minio_bucket, resolved_key, {"Content-Type": mime_type}
        )

    pending_urls = [
        MultipartPartUrlOut(
            part_number=pno,
            upload_url=_presign_part_put_url(resolved_key, resolved_uid, pno),
        )
        for pno in range(1, total_parts + 1)
        if pno not in uploaded_by_no
    ]
    uploaded_out = [
        MultipartUploadedPartOut(part_number=pno, etag=etag)
        for pno, etag in sorted(uploaded_by_no.items())
    ]
    return MultipartUploadInitOut(
        key=resolved_key,
        upload_id=resolved_uid,
        chunk_size_bytes=chunk_bytes,
        total_parts=total_parts,
        uploaded_parts=uploaded_out,
        parts=pending_urls,
    )


def complete_multipart_upload(
    request_id: str,
    *,
    key: str,
    upload_id: str,
    filename: str,
    size: int,
    mime_type: str,
    parts: list[tuple[int, str]],
) -> AttachmentMeta:
    """完成分片合并，并在对象存储侧二次核验真实字节大小（超限立即删对象拒绝，038）。"""
    validate_multipart_attachment(filename=filename, size=size, mime_type=mime_type)
    resolved_key = assert_request_attachment_key(request_id, key)
    _ensure_bucket()
    client = _minio_client()

    ordered_parts = [
        Part(pno, etag.strip('"'))
        for pno, etag in sorted(parts, key=lambda item: item[0])
    ]
    try:
        client._complete_multipart_upload(
            settings.minio_bucket, resolved_key, upload_id.strip(), ordered_parts
        )
        stat = client.stat_object(settings.minio_bucket, resolved_key)
    except S3Error as exc:
        raise AppError("INVALID_INPUT", f"合并分片失败：{exc.code}") from exc

    actual_size = int(getattr(stat, "size", 0) or 0)
    max_bytes = settings.max_multipart_attachment_size_mb * 1024 * 1024
    if actual_size <= 0 or actual_size > max_bytes:
        try:
            client.remove_object(settings.minio_bucket, resolved_key)
        except S3Error:
            pass
        raise AppError(
            "INVALID_INPUT",
            f"分片合并后实际大小（{actual_size} B）超出 {settings.max_multipart_attachment_size_mb}MB 上限，已拒绝并清理",
        )
    return AttachmentMeta(
        key=resolved_key,
        name=filename,
        size=actual_size,
        mime=mime_type,
    )


def abort_multipart_upload(request_id: str, *, key: str, upload_id: str) -> None:
    """中止未完成的分片上传会话并释放孤儿分片（038）。"""
    resolved_key = assert_request_attachment_key(request_id, key)
    _ensure_bucket()
    try:
        _minio_client()._abort_multipart_upload(
            settings.minio_bucket, resolved_key, upload_id.strip()
        )
    except S3Error:
        return


def preview_request_attachment(
    attachments: list[dict[str, Any]], key: str, *, max_chars: int = 8000
) -> AttachmentPreviewOut:
    """在线提取需求附件的安全文本预览（支持 .docx / .xlsx / .pdf / 纯文本 / CSV / Markdown，038）。"""
    att = next((item for item in attachments if item.get("key") == key), None)
    if att is None:
        raise AppError("NOT_FOUND", "附件不存在")
    filename = str(att.get("name") or "attachment")
    mime = str(att.get("mime") or "application/octet-stream")
    declared_size = int(att.get("size") or 0)

    max_read = min(
        max(settings.max_attachment_size_mb, settings.max_multipart_attachment_size_mb)
        * 1024
        * 1024,
        32 * 1024 * 1024,
    )
    resp: Any = None
    try:
        resp = _minio_client().get_object(settings.minio_bucket, key)
        raw = resp.read(max_read + 1)
    except S3Error as exc:
        raise AppError("NOT_FOUND", "附件对象不存在") from exc
    finally:
        if resp is not None:
            try:
                resp.close()
            finally:
                resp.release_conn()

    if len(raw) > max_read:
        return AttachmentPreviewOut(
            key=key,
            filename=filename,
            mime_type=mime,
            size_bytes=declared_size,
            content=None,
            truncated=True,
        )

    doc_detail = extract_document_detail(filename, mime, raw, max_chars=max_chars + 1)
    if doc_detail.text is not None:
        truncated = len(doc_detail.text) > max_chars or doc_detail.truncated
        return AttachmentPreviewOut(
            key=key,
            filename=filename,
            mime_type=mime,
            size_bytes=declared_size or len(raw),
            content=doc_detail.text[:max_chars],
            truncated=truncated,
        )

    if doc_detail.format != "unknown":
        notice = (
            format_extract_error(doc_detail)
            if doc_detail.reason in {"encrypted", "image_only"}
            else None
        )
        return AttachmentPreviewOut(
            key=key,
            filename=filename,
            mime_type=mime,
            size_bytes=declared_size or len(raw),
            content=notice,
            truncated=False,
        )

    if b"\x00" not in raw[:4096]:
        decoded = raw.decode("utf-8", errors="replace")
        truncated = len(decoded) > max_chars
        return AttachmentPreviewOut(
            key=key,
            filename=filename,
            mime_type=mime,
            size_bytes=declared_size or len(raw),
            content=decoded[:max_chars],
            truncated=truncated,
        )

    return AttachmentPreviewOut(
        key=key,
        filename=filename,
        mime_type=mime,
        size_bytes=declared_size or len(raw),
        content=None,
        truncated=False,
    )


def build_object_key(request_id: str, filename: str) -> str:
    """对象键：attachments/{request_id}/{uuid}-{filename}。"""
    return f"attachments/{request_id}/{uuid.uuid4().hex}-{filename}"


def presign_upload(
    request_id: str, *, filename: str, size: int, mime_type: str
) -> AttachmentUploadOut:
    """校验 + 生成 POST Policy 上传凭据（不落库，落库由端点回填元数据）。

    ⚠️ 用 POST Policy 而非预签名 PUT，是为了让**对象存储本身**强制大小上限。

    预签名 PUT（`presigned_put_object`）无法携带任何长度条件：S3 协议里长度
    约束只存在于 policy 的 `content-length-range`。此前只校验客户端**声明**的
    `size`，攻击者可以声明 1 字节、实际 PUT 任意大小 —— `MAX_ATTACHMENT_SIZE_MB`
    形同虚设。改成 POST Policy 后，超限请求由 MinIO 直接返回
    `400 EntityTooLarge`，不依赖客户端自觉。

    `content-length-range` 的下限取 1：空文件没有意义，且能在存储层一并拒绝。
    """
    validate_attachment(filename=filename, size=size, mime_type=mime_type)
    _ensure_bucket()

    max_bytes = settings.max_attachment_size_mb * 1024 * 1024
    key = build_object_key(request_id, filename)

    policy = PostPolicy(settings.minio_bucket, datetime.now(UTC) + _PUT_EXPIRY)
    policy.add_content_length_range_condition(1, max_bytes)
    # 键名钉死，防止客户端改路径把附件写到别处（覆盖他人对象/逃出 attachments 前缀）。
    #
    # 不钉 `$Content-Type`：multipart 表单的每一部分自带 content-type，与 policy 里的
    # 等值条件极易冲突（实测直接 403 Policy Condition failed），而且客户端本来就能
    # 自由声明 content-type —— 钉它既拦不住伪造、又制造故障。
    # 实际类型由 validate_attachment 的白名单决定（那才是权威判断点）。
    policy.add_equals_condition("$key", key)

    fields = _minio_client().presigned_post_policy(policy)
    # `key` 不在返回的签名字段里，但 policy 已为它设定等值条件，
    # 客户端必须把它随表单一起提交，否则存储端报 "Policy Condition failed"。
    fields["key"] = key

    return AttachmentUploadOut(
        key=key,
        name=filename,
        size=size,
        mime=mime_type,
        upload_url=f"{_upload_base_url()}/{settings.minio_bucket}",
        upload_fields=fields,
    )


def _upload_base_url() -> str:
    """对象存储的**浏览器可访问**基址（客户端直连上传用）。"""
    raw = (settings.minio_public_endpoint or "").strip() or settings.minio_endpoint
    host, secure = parse_minio_endpoint(raw, settings.minio_secure)
    scheme = "https" if secure else "http"
    return f"{scheme}://{host}"


def presign_get(key: str) -> str:
    """生成预签名 GET URL（下载，O-05）。

    当配置了不同于容器内 `MINIO_ENDPOINT` 的 `MINIO_PUBLIC_ENDPOINT`（例如 `https://s3.example.com`
    或 `files.example.com:9000`）时，使用绑定对外 `Host` 且预设 `region` 的离线签名客户端直接签发
    合法 V4 URL，消除远程浏览器拿到 `http://minio:9000/...` 无法解析的问题。
    """
    _ensure_bucket()
    public_raw = (settings.minio_public_endpoint or "").strip()
    internal_host, internal_secure = parse_minio_endpoint(
        settings.minio_endpoint, settings.minio_secure
    )
    if public_raw:
        pub_host, pub_secure = parse_minio_endpoint(public_raw, settings.minio_secure)
        if (pub_host, pub_secure) != (internal_host, internal_secure):
            signer = _public_presign_minio_client(
                pub_host,
                settings.minio_access_key,
                settings.minio_secret_key,
                pub_secure,
            )
            return signer.presigned_get_object(
                settings.minio_bucket, key, expires=_GET_EXPIRY
            )
    return _minio_client().presigned_get_object(
        settings.minio_bucket, key, expires=_GET_EXPIRY
    )


async def attachment_exists(request: Request, key: str) -> dict | None:
    """在 requests.attachments 元数据中查找附件；找不到抛 404。"""
    for att in request.attachments or []:
        if att.get("key") == key:
            return att
    return None


def normalize_key(raw_key: str) -> str:
    """路径参数中的 key 可能带编码/前缀，统一还原。"""
    return unquote(raw_key)


def _object_exists(key: str) -> bool:
    """MinIO 对象是否存在（下载时二次确认）。"""
    try:
        _minio_client().stat_object(settings.minio_bucket, key)
        return True
    except S3Error:
        return False


def download_url(attachments: list[dict], key: str) -> str:
    """校验元数据存在后返回预签名 GET URL。

    入参是 `requests.attachments` 的纯数据副本（而不是 ORM 对象）：本函数会被
    `asyncio.to_thread` 丢到工作线程执行，碰 ORM 才有线程安全隐患。
    """
    att = None
    for item in attachments:
        if item.get("key") == key:
            att = item
            break
    if att is None:
        raise AppError("NOT_FOUND", "附件不存在")
    if not _object_exists(key):
        raise AppError("NOT_FOUND", "附件对象不存在")
    return presign_get(key)


# ---------------------------------------------------------------------------
# 异步包装：MinIO SDK 是同步的，直接在 async 端点里调用会阻塞事件循环
# （API 只有 2 个 worker，并发下载时全站一起变慢）。统一丢线程池。
# ---------------------------------------------------------------------------


async def presign_upload_async(
    request_id: str, *, filename: str, size: int, mime_type: str
) -> AttachmentUploadOut:
    return await asyncio.to_thread(
        presign_upload, request_id, filename=filename, size=size, mime_type=mime_type
    )


async def presign_get_async(key: str) -> str:
    return await asyncio.to_thread(presign_get, key)


async def download_url_async(attachments: list[dict], key: str) -> str:
    return await asyncio.to_thread(download_url, attachments, key)


async def init_multipart_upload_async(
    request_id: str,
    *,
    filename: str,
    size: int,
    mime_type: str,
    upload_id: str | None = None,
    key: str | None = None,
) -> MultipartUploadInitOut:
    return await asyncio.to_thread(
        init_multipart_upload,
        request_id,
        filename=filename,
        size=size,
        mime_type=mime_type,
        upload_id=upload_id,
        key=key,
    )


async def complete_multipart_upload_async(
    request_id: str,
    *,
    key: str,
    upload_id: str,
    filename: str,
    size: int,
    mime_type: str,
    parts: list[tuple[int, str]],
) -> AttachmentMeta:
    return await asyncio.to_thread(
        complete_multipart_upload,
        request_id,
        key=key,
        upload_id=upload_id,
        filename=filename,
        size=size,
        mime_type=mime_type,
        parts=parts,
    )


async def abort_multipart_upload_async(
    request_id: str, *, key: str, upload_id: str
) -> None:
    await asyncio.to_thread(
        abort_multipart_upload, request_id, key=key, upload_id=upload_id
    )


async def preview_request_attachment_async(
    attachments: list[dict[str, Any]], key: str, *, max_chars: int = 8000
) -> AttachmentPreviewOut:
    return await asyncio.to_thread(
        preview_request_attachment, attachments, key, max_chars=max_chars
    )


# ---------------------------------------------------------------------------
# 沙箱产出（服务端直传）
# ---------------------------------------------------------------------------


# 单文件上限与 settings 里的一致，但这里单独取一次便于函数内早退，
# 避免在流式循环里反复读配置对象。
def build_artifact_key(run_id: str, execution_id: str, filename: str) -> str:
    """沙箱制品对象键：`artifacts/{run_id}/{execution_id}/{filename}`。

    不加随机前缀（与附件不同）：同一执行内同名文件由调用方追加序号去重，
    保持键可预测，便于按执行前缀列出与批量清理。
    """
    # 去掉路径分隔符，防止文件名里的 `../` 逃出前缀
    safe = filename.replace("\\", "/").split("/")[-1] or "unnamed"
    return f"artifacts/{run_id}/{execution_id}/{safe}"


def put_bytes(
    run_id: str,
    execution_id: str,
    filename: str,
    data: bytes | io.IOBase | BinaryIO,
    mime: str | None = None,
) -> tuple[str, str]:
    """服务端直传一个制品到对象存储，返回 `(object_key, sha256)`。

    Args:
        run_id: 所属 Run。
        execution_id: 产生该制品的沙箱执行。
        filename: 文件名（会去掉路径部分，防止 `../` 逃逸前缀）。
        data: 文件内容；传 `bytes` 或可读流。流式传入时按块读取并同步算指纹，
            避免把大文件整个读进内存（单文件上限 20MB，但并发时会放大）。
        mime: MIME 类型，未知则留空。

    Returns:
        (object_key, sha256_hex)

    Raises:
        AppError: 内容为空或超过单文件上限 → `INVALID_INPUT`。

    sha256 由**服务端**计算，不采信调用方传入的指纹：沙箱里的脚本不可信，
    让它自报指纹等于把完整性校验交给被校验方。
    """
    max_bytes = settings.sbx_artifact_max_file_mb * 1024 * 1024

    hasher = hashlib.sha256()
    if isinstance(data, bytes):
        if not data:
            raise AppError("INVALID_INPUT", "制品内容为空")
        if len(data) > max_bytes:
            raise AppError(
                "INVALID_INPUT",
                f"制品超过单文件上限 {settings.sbx_artifact_max_file_mb}MB: {filename}",
            )
        hasher.update(data)
        # MinIO's runtime implementation calls ``read`` on the body even though
        # the type annotation is BinaryIO; wrap bytes instead of relying on the
        # SDK accepting raw bytes.
        body: BinaryIO = io.BytesIO(data)
        length = len(data)
    else:
        # 流式：先完整读一遍算指纹与长度，再 seek(0) 供上传。
        # 这样能精确拿到长度（MinIO put_object 需要 length），且不必二次缓冲整份内容。
        total = 0
        while chunk := data.read(1024 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise AppError(
                    "INVALID_INPUT",
                    f"制品超过单文件上限 {settings.sbx_artifact_max_file_mb}MB: {filename}",
                )
            hasher.update(chunk)
        if total == 0:
            raise AppError("INVALID_INPUT", "制品内容为空")
        data.seek(0)
        body = cast(BinaryIO, data)
        length = total

    key = build_artifact_key(run_id, execution_id, filename)
    _ensure_bucket()
    _minio_client().put_object(
        settings.minio_bucket,
        key,
        body,
        length=length,
        content_type=mime or "application/octet-stream",
    )
    return key, hasher.hexdigest()


def artifact_get_url(key: str) -> str:
    """制品的预签名下载 URL。与附件走同一套 `presign_get`。"""
    return presign_get(key)


# ---------------------------------------------------------------------------
# 需求附件输入提取（029：供 Agent 提示词预览、多模态直读与沙箱只读挂载）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LoadedAttachment:
    """Worker 从对象存储提取后的单条需求附件快照。"""

    key: str
    original_name: str
    resolved_name: str
    mime: str
    size: int
    available: bool
    data: bytes | None = None
    error: str | None = None


def sanitize_input_filename(raw_name: str) -> str:
    """剥离路径穿越与控制字符，空名或纯点号统一归一化为 `attachment`。"""
    cleaned = raw_name.replace("\\", "/")
    parts = [seg.strip() for seg in cleaned.split("/") if seg.strip()]
    leaf = parts[-1] if parts else ""
    leaf = "".join(
        ch for ch in leaf if ch.isprintable() and ch not in {"\r", "\n", "\t"}
    )
    if not leaf or leaf.strip(".") == "":
        return "attachment"
    return leaf


def deduplicate_input_filenames(names: Sequence[str]) -> list[str]:
    """对输入附件名净化并确定性去重（同名依次追加 `_2`、`_3`，保留扩展名）。"""
    seen: set[str] = set()
    counters: dict[str, int] = {}
    resolved: list[str] = []
    for raw in names:
        base = sanitize_input_filename(raw)
        if base not in seen:
            seen.add(base)
            counters[base] = 1
            resolved.append(base)
            continue
        stem, ext = os.path.splitext(base)
        idx = counters.get(base, 1) + 1
        while True:
            candidate = f"{stem}_{idx}{ext}"
            if candidate not in seen:
                seen.add(candidate)
                counters[base] = idx
                resolved.append(candidate)
                break
            idx += 1
    return resolved


def load_request_attachments(
    attachments: Sequence[dict[str, Any]],
) -> list[LoadedAttachment]:
    """从对象存储批量读取需求附件；单个对象缺失（如未完成直传）时优雅降级。"""
    if not attachments:
        return []

    max_mb = max(
        settings.max_attachment_size_mb, settings.max_multipart_attachment_size_mb
    )
    max_bytes = max_mb * 1024 * 1024
    resolved_names = deduplicate_input_filenames(
        [str(item.get("name") or "") for item in attachments]
    )
    client = _minio_client()
    results: list[LoadedAttachment] = []

    for item, resolved_name in zip(attachments, resolved_names, strict=True):
        key = str(item.get("key") or "").strip()
        original_name = str(item.get("name") or resolved_name)
        mime = str(item.get("mime") or "application/octet-stream")
        declared_size = int(item.get("size") or 0)

        if not key:
            results.append(
                LoadedAttachment(
                    key="",
                    original_name=original_name,
                    resolved_name=resolved_name,
                    mime=mime,
                    size=declared_size,
                    available=False,
                    data=None,
                    error="缺少对象键",
                )
            )
            continue

        resp: Any = None
        try:
            resp = client.get_object(settings.minio_bucket, key)
            payload = resp.read(max_bytes + 1)
            if len(payload) > max_bytes:
                results.append(
                    LoadedAttachment(
                        key=key,
                        original_name=original_name,
                        resolved_name=resolved_name,
                        mime=mime,
                        size=declared_size,
                        available=False,
                        data=None,
                        error=f"附件大小超过 {max_mb}MB 上限",
                    )
                )
            else:
                results.append(
                    LoadedAttachment(
                        key=key,
                        original_name=original_name,
                        resolved_name=resolved_name,
                        mime=mime,
                        size=len(payload) or declared_size,
                        available=True,
                        data=payload,
                        error=None,
                    )
                )
        except (S3Error, OSError, ValueError) as exc:
            err_code = getattr(exc, "code", None)
            err_msg = f"{err_code}: {exc}" if err_code else str(exc)
            results.append(
                LoadedAttachment(
                    key=key,
                    original_name=original_name,
                    resolved_name=resolved_name,
                    mime=mime,
                    size=declared_size,
                    available=False,
                    data=None,
                    error=err_msg,
                )
            )
        finally:
            if resp is not None:
                try:
                    resp.close()
                finally:
                    resp.release_conn()

    return results


async def load_request_attachments_async(
    attachments: Sequence[dict[str, Any]],
) -> list[LoadedAttachment]:
    """异步包装：在线程池中拉取需求附件，不阻塞事件循环。"""
    if not attachments:
        return []
    return await asyncio.to_thread(load_request_attachments, list(attachments))


# ---------------------------------------------------------------------------
# 工作流上游阶段制品提取（032：供 pipeline 后续阶段与 map_reduce 汇聚节点只读挂载与预览）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UpstreamArtifactRef:
    """待提取的上游阶段制品元数据引用。"""

    artifact_id: str
    object_key: str
    filename: str
    mime_type: str | None
    size_bytes: int
    source_label: str


@dataclass(frozen=True)
class LoadedUpstreamArtifact:
    """Worker 从对象存储提取并去重命名后的单条上游阶段制品快照。"""

    artifact_id: str
    object_key: str
    original_name: str
    resolved_name: str
    mime: str
    size: int
    source_label: str
    available: bool
    data: bytes | None = None
    error: str | None = None


def load_upstream_artifacts(
    refs: Sequence[UpstreamArtifactRef],
) -> list[LoadedUpstreamArtifact]:
    """从对象存储受界提取上游阶段制品；多分支同名文件确定性去重，单文件异常优雅降级。"""
    if not refs:
        return []

    max_files = settings.sbx_artifact_max_files
    max_file_bytes = settings.sbx_artifact_max_file_mb * 1024 * 1024
    max_total_bytes = settings.sbx_artifact_max_total_mb * 1024 * 1024

    bounded_refs = list(refs[:max_files])
    resolved_names = deduplicate_input_filenames(
        [item.filename or "artifact" for item in bounded_refs]
    )
    client = _minio_client()
    results: list[LoadedUpstreamArtifact] = []
    consumed_bytes = 0

    for item, resolved_name in zip(bounded_refs, resolved_names, strict=True):
        key = (item.object_key or "").strip()
        original_name = item.filename or resolved_name
        mime = (item.mime_type or "application/octet-stream").strip()
        declared_size = int(item.size_bytes or 0)

        if not key:
            results.append(
                LoadedUpstreamArtifact(
                    artifact_id=item.artifact_id,
                    object_key="",
                    original_name=original_name,
                    resolved_name=resolved_name,
                    mime=mime,
                    size=declared_size,
                    source_label=item.source_label,
                    available=False,
                    data=None,
                    error="缺少对象键",
                )
            )
            continue

        if consumed_bytes >= max_total_bytes:
            results.append(
                LoadedUpstreamArtifact(
                    artifact_id=item.artifact_id,
                    object_key=key,
                    original_name=original_name,
                    resolved_name=resolved_name,
                    mime=mime,
                    size=declared_size,
                    source_label=item.source_label,
                    available=False,
                    data=None,
                    error=f"上游制品总大小超过 {settings.sbx_artifact_max_total_mb}MB 上限",
                )
            )
            continue

        resp: Any = None
        try:
            resp = client.get_object(settings.minio_bucket, key)
            payload = resp.read(max_file_bytes + 1)
            if len(payload) > max_file_bytes:
                results.append(
                    LoadedUpstreamArtifact(
                        artifact_id=item.artifact_id,
                        object_key=key,
                        original_name=original_name,
                        resolved_name=resolved_name,
                        mime=mime,
                        size=declared_size,
                        source_label=item.source_label,
                        available=False,
                        data=None,
                        error=f"单文件超过 {settings.sbx_artifact_max_file_mb}MB 上限",
                    )
                )
            elif consumed_bytes + len(payload) > max_total_bytes:
                results.append(
                    LoadedUpstreamArtifact(
                        artifact_id=item.artifact_id,
                        object_key=key,
                        original_name=original_name,
                        resolved_name=resolved_name,
                        mime=mime,
                        size=declared_size,
                        source_label=item.source_label,
                        available=False,
                        data=None,
                        error=f"上游制品总大小超过 {settings.sbx_artifact_max_total_mb}MB 上限",
                    )
                )
            else:
                consumed_bytes += len(payload)
                results.append(
                    LoadedUpstreamArtifact(
                        artifact_id=item.artifact_id,
                        object_key=key,
                        original_name=original_name,
                        resolved_name=resolved_name,
                        mime=mime,
                        size=len(payload) or declared_size,
                        source_label=item.source_label,
                        available=True,
                        data=payload,
                        error=None,
                    )
                )
        except (S3Error, OSError, ValueError) as exc:
            err_code = getattr(exc, "code", None)
            err_msg = f"{err_code}: {exc}" if err_code else str(exc)
            results.append(
                LoadedUpstreamArtifact(
                    artifact_id=item.artifact_id,
                    object_key=key,
                    original_name=original_name,
                    resolved_name=resolved_name,
                    mime=mime,
                    size=declared_size,
                    source_label=item.source_label,
                    available=False,
                    data=None,
                    error=err_msg,
                )
            )
        finally:
            if resp is not None:
                try:
                    resp.close()
                finally:
                    resp.release_conn()

    return results


async def load_upstream_artifacts_async(
    refs: Sequence[UpstreamArtifactRef],
) -> list[LoadedUpstreamArtifact]:
    """异步包装：在线程池中提取上游阶段制品。"""
    if not refs:
        return []
    return await asyncio.to_thread(load_upstream_artifacts, list(refs))


# ---------------------------------------------------------------------------
# 制品页内受界预览（030：避免浏览器跨源直连 MinIO CORS 与超大文件全量传输）
# ---------------------------------------------------------------------------

_PREVIEW_TEXT_MAX_BYTES = 256 * 1024
_PREVIEW_IMAGE_MAX_BYTES = 8 * 1024 * 1024
_RASTER_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_SAFE_RASTER_MIME_SET = frozenset(_RASTER_IMAGE_MIMES.values())
_PREVIEW_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".log",
        ".py",
        ".sh",
        ".sql",
        ".yaml",
        ".yml",
        ".xml",
        ".html",
        ".htm",
        ".svg",
        ".css",
        ".js",
        ".ts",
        ".tsx",
        ".ini",
        ".toml",
        ".cfg",
    }
)


@dataclass(frozen=True)
class ArtifactPreview:
    """单份制品的受界在线预览数据。"""

    kind: str
    filename: str
    mime_type: str | None
    size_bytes: int
    content: str | None = None
    data_url: str | None = None
    truncated: bool = False
    message: str | None = None


def classify_artifact_preview_kind(filename: str, mime_type: str | None) -> str:
    """根据扩展名与 MIME 判定安全的页内预览类型（SVG/HTML 强制按源码文本预览，杜绝 XSS）。"""
    _, ext = os.path.splitext(filename.lower())
    lowered_mime = (mime_type or "").lower().split(";", 1)[0].strip()

    # SVG / HTML 绝不走富媒体渲染，统一降级为纯文本源码查看
    if ext in {".svg", ".html", ".htm"} or lowered_mime in {
        "image/svg+xml",
        "text/html",
    }:
        return "text"

    if lowered_mime in _SAFE_RASTER_MIME_SET or (
        ext in _RASTER_IMAGE_MIMES and lowered_mime in {"", "application/octet-stream"}
    ):
        return "image"

    if ext in {".md", ".markdown"} or lowered_mime == "text/markdown":
        return "markdown"

    if ext in {".mmd", ".mermaid"}:
        return "mermaid"

    if ext == ".pdf" or lowered_mime == "application/pdf":
        return "pdf"

    if ext in {".csv", ".tsv"} or lowered_mime in {
        "text/csv",
        "application/csv",
        "text/tab-separated-values",
    }:
        return "csv"

    if ext in {".json", ".jsonl"} or lowered_mime == "application/json":
        return "json"

    if (
        ext in _PREVIEW_TEXT_EXTS
        or lowered_mime.startswith("text/")
        or lowered_mime
        in {
            "application/xml",
            "application/javascript",
            "application/x-yaml",
            "application/yaml",
            "application/sql",
        }
    ):
        return "text"

    return "unsupported"


def read_artifact_preview(
    *,
    object_key: str,
    filename: str,
    mime_type: str | None,
    size_bytes: int,
) -> ArtifactPreview:
    """从对象存储受界读取制品内容用于在线预览。"""
    kind = classify_artifact_preview_kind(filename, mime_type)
    if kind == "unsupported":
        return ArtifactPreview(
            kind="unsupported",
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            message="该文件格式暂不支持页内预览，请点击下载查看。",
        )

    if kind in {"image", "pdf"} and size_bytes > _PREVIEW_IMAGE_MAX_BYTES:
        label = "图片" if kind == "image" else "PDF 文档"
        return ArtifactPreview(
            kind="unsupported",
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            message=f"{label}超过 8MB 在线预览上限，请下载原文件查看。",
        )

    read_limit = (
        _PREVIEW_IMAGE_MAX_BYTES
        if kind in {"image", "pdf"}
        else _PREVIEW_TEXT_MAX_BYTES
    )
    resp: Any = None
    try:
        resp = _minio_client().get_object(settings.minio_bucket, object_key)
        raw = resp.read(read_limit + 1)
    except S3Error as exc:
        raise AppError("NOT_FOUND", "制品对象不存在") from exc
    finally:
        if resp is not None:
            try:
                resp.close()
            finally:
                resp.release_conn()

    if kind == "image":
        if len(raw) > _PREVIEW_IMAGE_MAX_BYTES:
            return ArtifactPreview(
                kind="unsupported",
                filename=filename,
                mime_type=mime_type,
                size_bytes=size_bytes,
                message="图片超过 8MB 在线预览上限，请下载原图查看。",
            )
        _, ext = os.path.splitext(filename.lower())
        lowered_mime = (mime_type or "").lower().split(";", 1)[0].strip()
        safe_mime = (
            lowered_mime
            if lowered_mime in _SAFE_RASTER_MIME_SET
            else _RASTER_IMAGE_MIMES.get(ext, "image/png")
        )
        encoded = base64.b64encode(raw).decode("ascii")
        return ArtifactPreview(
            kind="image",
            filename=filename,
            mime_type=safe_mime,
            size_bytes=size_bytes or len(raw),
            data_url=f"data:{safe_mime};base64,{encoded}",
            truncated=False,
        )

    if kind == "pdf":
        if len(raw) > _PREVIEW_IMAGE_MAX_BYTES:
            return ArtifactPreview(
                kind="unsupported",
                filename=filename,
                mime_type=mime_type,
                size_bytes=size_bytes,
                message="PDF 文档超过 8MB 在线预览上限，请下载原文件查看。",
            )
        detail = extract_document_detail(
            filename, mime_type or "application/pdf", raw, max_chars=60_000
        )
        if detail.text:
            return ArtifactPreview(
                kind="pdf",
                filename=filename,
                mime_type="application/pdf",
                size_bytes=size_bytes or len(raw),
                content=detail.text,
                truncated=detail.truncated,
                message="PDF 文档较长，当前仅展示前 60,000 字文本摘要；完整排版请下载原文件。"
                if detail.truncated
                else None,
            )
        return ArtifactPreview(
            kind="pdf",
            filename=filename,
            mime_type="application/pdf",
            size_bytes=size_bytes or len(raw),
            content=None,
            truncated=False,
            message=format_extract_error(detail),
        )

    truncated = len(raw) > _PREVIEW_TEXT_MAX_BYTES
    chunk = raw[:_PREVIEW_TEXT_MAX_BYTES]
    if b"\x00" in chunk[:4096]:
        return ArtifactPreview(
            kind="unsupported",
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            message="检测到二进制内容，请下载文件后查看。",
        )
    decoded = chunk.decode("utf-8", errors="replace")
    return ArtifactPreview(
        kind=kind,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size_bytes or len(raw),
        content=decoded,
        truncated=truncated,
        message="文件较大，当前仅展示前 256 KB 预览内容；如需全量数据请下载原文件。"
        if truncated
        else None,
    )


async def read_artifact_preview_async(
    *,
    object_key: str,
    filename: str,
    mime_type: str | None,
    size_bytes: int,
) -> ArtifactPreview:
    """异步包装：在线程池中读取受界预览。"""
    return await asyncio.to_thread(
        read_artifact_preview,
        object_key=object_key,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size_bytes,
    )


_logger = logging.getLogger(__name__)


async def delete_object_best_effort(object_key: str) -> None:
    """最佳努力删除对象存储中的文件（用于数据留存清理，不中断数据库事务）。"""
    cleaned = (object_key or "").strip()
    if not cleaned:
        return

    def _remove() -> None:
        _minio_client().remove_object(settings.minio_bucket, cleaned)

    try:
        await asyncio.to_thread(_remove)
    except (S3Error, OSError, RuntimeError) as exc:
        _logger.warning(
            "best-effort MinIO remove_object failed for %s: %s", cleaned, exc
        )
