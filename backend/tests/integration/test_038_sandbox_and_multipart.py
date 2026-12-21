"""038 验收测试：沙箱内核级强隔离（seccomp / gVisor / GPU）、大文件分片续传与安全文档解析。"""

from __future__ import annotations

import io
import json
import zipfile
import zlib
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.executors.sandbox_client import SandboxRun
from app.services import artifact_service


def _make_docx_bytes(
    paragraph_text: str, table_cell_text: str = "季度营收 1200 万"
) -> bytes:
    buf = io.BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        f"<w:p><w:r><w:t>{paragraph_text}</w:t></w:r></w:p>"
        f"<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{table_cell_text}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    shared = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>指标名称</t></si><si><t>完成率</t></si></sst>"
    )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>核心转化</t></is></c><c r="B2"><v>98.5</v></c></row>'
        "</sheetData></worksheet>"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", shared)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def _make_simple_pdf_bytes(text: str) -> bytes:
    content_stream = zlib.compress(
        f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    )
    pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        + f"4 0 obj << /Length {len(content_stream)} /Filter /FlateDecode >>\nstream\n".encode(
            "ascii"
        )
        + content_stream
        + b"\nendstream\nendobj\n%%EOF\n"
    )
    return pdf


def test_sandbox_seccomp_gvisor_runtime_and_gpu_config(monkeypatch):
    # 1. 非白名单运行时在 Settings 启动校验即拒绝
    with pytest.raises(ValidationError):
        Settings(sbx_runtime="untrusted-custom-runtime")

    # 2. 默认 builtin seccomp 注入高危系统调用过滤
    sbx = SandboxRun(
        execution_id="exec-038-1",
        language="python",
        code="print(1)",
        timeout_s=10,
    )
    sbx._egress = SimpleNamespace(
        source_ip="172.30.0.3", source_ipv6=None, dns_proxy_ip="172.30.0.2"
    )
    default_kwargs = sbx._container_kwargs()
    sec_opts = default_kwargs["security_opt"]
    assert "no-new-privileges" in sec_opts
    seccomp_entries = [opt for opt in sec_opts if opt.startswith("seccomp=")]
    assert len(seccomp_entries) == 1
    seccomp_doc = json.loads(seccomp_entries[0].split("=", 1)[1])
    blocked_names = set(seccomp_doc["syscalls"][0]["names"])
    for dangerous in (
        "bpf",
        "ptrace",
        "mount",
        "kexec_load",
        "unshare",
        "keyctl",
        "io_uring_setup",
    ):
        assert dangerous in blocked_names
    assert "runtime" not in default_kwargs
    assert "device_requests" not in default_kwargs

    # 3. 开启 gVisor (runsc) 与 GPU 算力卡透传
    monkeypatch.setattr(settings, "sbx_runtime", "runsc")
    monkeypatch.setattr(settings, "sbx_gpu_enabled", True)
    monkeypatch.setattr(settings, "sbx_gpu_devices", "0,1")
    ext_kwargs = sbx._container_kwargs()
    assert ext_kwargs["runtime"] == "runsc"
    assert len(ext_kwargs["device_requests"]) == 1
    dev_req = ext_kwargs["device_requests"][0]
    assert dev_req["DeviceIDs"] == ["0", "1"]
    assert dev_req["Capabilities"] == [["gpu"]]


async def test_multipart_resumable_upload_size_guard_and_cross_request_isolation(
    client, make_headers, monkeypatch
):
    headers = await make_headers(role="member")

    class _FakePartObj:
        def __init__(
            self, part_number: int, etag: str, size: int = 5 * 1024 * 1024
        ) -> None:
            self.part_number = part_number
            self.etag = etag
            self.size = size

    class _FakeMultipartMinio:
        def __init__(self) -> None:
            self.uploads: dict[tuple[str, str], dict[int, tuple[str, bytes]]] = {}
            self.objects: dict[tuple[str, str], bytes] = {}
            self.aborted: list[tuple[str, str]] = []

        def bucket_exists(self, _bucket: str) -> bool:
            return True

        def _create_multipart_upload(
            self, _bucket: str, key: str, _headers: dict
        ) -> str:
            uid = "up-session-001"
            self.uploads[(key, uid)] = {}
            return uid

        def _list_parts(self, _bucket: str, key: str, upload_id: str, **_kwargs):
            parts_map = self.uploads.get((key, upload_id), {})
            return SimpleNamespace(
                parts=[
                    _FakePartObj(pno, etag, len(data))
                    for pno, (etag, data) in sorted(parts_map.items())
                ],
                is_truncated=False,
                next_part_number_marker=None,
            )

        def get_presigned_url(
            self,
            method: str,
            bucket: str,
            key: str,
            expires=None,
            extra_query_params=None,
        ) -> str:
            qs = "&".join(f"{k}={v}" for k, v in (extra_query_params or {}).items())
            return f"http://minio.local/{bucket}/{key}?method={method}&{qs}"

        def _complete_multipart_upload(
            self, bucket: str, key: str, upload_id: str, parts: list
        ):
            parts_map = self.uploads.get((key, upload_id), {})
            merged = b"".join(
                parts_map.get(p.part_number, ("", b"x" * 1024))[1] for p in parts
            )
            self.objects[(bucket, key)] = merged
            return SimpleNamespace(object_name=key)

        def _abort_multipart_upload(
            self, _bucket: str, key: str, upload_id: str
        ) -> None:
            self.uploads.pop((key, upload_id), None)
            self.aborted.append((key, upload_id))

        def stat_object(self, bucket: str, key: str):
            raw = self.objects[(bucket, key)]
            return SimpleNamespace(size=len(raw))

        def remove_object(self, bucket: str, key: str) -> None:
            self.objects.pop((bucket, key), None)

        def get_object(self, bucket: str, key: str):
            raw = self.objects[(bucket, key)]
            return SimpleNamespace(
                read=lambda n=-1: raw[:n] if n >= 0 else raw,
                close=lambda: None,
                release_conn=lambda: None,
            )

    fake_s3 = _FakeMultipartMinio()
    artifact_service.reset_bucket_probe()
    monkeypatch.setattr("app.services.artifact_service.Minio", lambda *a, **kw: fake_s3)
    monkeypatch.setattr(settings, "multipart_chunk_size_mb", 5)
    monkeypatch.setattr(settings, "max_multipart_attachment_size_mb", 50)

    req1 = (
        await client.post(
            "/api/v1/requests", headers=headers, json={"title": "大文件分片需求 1"}
        )
    ).json()
    req2 = (
        await client.post(
            "/api/v1/requests", headers=headers, json={"title": "隔离测试需求 2"}
        )
    ).json()

    # 1. 初始化 12MB 文件（按 5MB 分片共 3 片）
    total_size = 12 * 1024 * 1024
    init_res = await client.post(
        f"/api/v1/requests/{req1['id']}/attachments/multipart/init",
        headers=headers,
        json={
            "filename": "dataset.zip",
            "size": total_size,
            "mime_type": "application/zip",
        },
    )
    assert init_res.status_code == 200, init_res.text
    init_body = init_res.json()
    assert init_body["upload_id"] == "up-session-001"
    assert init_body["total_parts"] == 3
    assert len(init_body["parts"]) == 3
    key = init_body["key"]

    # 2. 模拟客户端已上传第 1 片后网络中断，携带 upload_id + key 断点续传
    fake_s3.uploads[(key, "up-session-001")][1] = (
        "etag-part-1",
        b"a" * (5 * 1024 * 1024),
    )
    resume_res = await client.post(
        f"/api/v1/requests/{req1['id']}/attachments/multipart/init",
        headers=headers,
        json={
            "filename": "dataset.zip",
            "size": total_size,
            "mime_type": "application/zip",
            "upload_id": "up-session-001",
            "key": key,
        },
    )
    assert resume_res.status_code == 200, resume_res.text
    resume_body = resume_res.json()
    assert resume_body["uploaded_parts"] == [{"part_number": 1, "etag": "etag-part-1"}]
    assert [p["part_number"] for p in resume_body["parts"]] == [2, 3]

    # 3. 跨需求伪造 key 前缀越权续传或合并 → 400
    cross_res = await client.post(
        f"/api/v1/requests/{req2['id']}/attachments/multipart/init",
        headers=headers,
        json={
            "filename": "dataset.zip",
            "size": total_size,
            "mime_type": "application/zip",
            "upload_id": "up-session-001",
            "key": key,
        },
    )
    assert cross_res.status_code == 400

    # 4. 补齐第 2、3 片并合并完成
    fake_s3.uploads[(key, "up-session-001")][2] = (
        "etag-part-2",
        b"b" * (5 * 1024 * 1024),
    )
    fake_s3.uploads[(key, "up-session-001")][3] = (
        "etag-part-3",
        b"c" * (2 * 1024 * 1024),
    )
    comp_res = await client.post(
        f"/api/v1/requests/{req1['id']}/attachments/multipart/complete",
        headers=headers,
        json={
            "key": key,
            "upload_id": "up-session-001",
            "filename": "dataset.zip",
            "size": total_size,
            "mime_type": "application/zip",
            "parts": [
                {"part_number": 1, "etag": "etag-part-1"},
                {"part_number": 2, "etag": "etag-part-2"},
                {"part_number": 3, "etag": "etag-part-3"},
            ],
        },
    )
    assert comp_res.status_code == 200, comp_res.text
    detail_req1 = (
        await client.get(f"/api/v1/requests/{req1['id']}", headers=headers)
    ).json()
    assert any(
        att["key"] == key and att["size"] == total_size
        for att in detail_req1["attachments"]
    )

    # 5. 若客户端谎报 size=10MB 但实际分片合并出 55MB（超 50MB 上限）→ 自动删对象并返回 400
    monkeypatch.setattr(settings, "max_multipart_attachment_size_mb", 10)
    init_big = (
        await client.post(
            f"/api/v1/requests/{req1['id']}/attachments/multipart/init",
            headers=headers,
            json={
                "filename": "lie.zip",
                "size": 5 * 1024 * 1024,
                "mime_type": "application/zip",
            },
        )
    ).json()
    lie_key = init_big["key"]
    fake_s3.uploads[(lie_key, init_big["upload_id"])][1] = (
        "etag-lie",
        b"z" * (11 * 1024 * 1024),
    )
    lie_complete = await client.post(
        f"/api/v1/requests/{req1['id']}/attachments/multipart/complete",
        headers=headers,
        json={
            "key": lie_key,
            "upload_id": init_big["upload_id"],
            "filename": "lie.zip",
            "size": 5 * 1024 * 1024,
            "mime_type": "application/zip",
            "parts": [{"part_number": 1, "etag": "etag-lie"}],
        },
    )
    assert lie_complete.status_code == 400
    assert (settings.minio_bucket, lie_key) not in fake_s3.objects

    # 6. abort 清理未完成分片
    init_abort = (
        await client.post(
            f"/api/v1/requests/{req1['id']}/attachments/multipart/init",
            headers=headers,
            json={
                "filename": "cancel.zip",
                "size": 5 * 1024 * 1024,
                "mime_type": "application/zip",
            },
        )
    ).json()
    abort_res = await client.post(
        f"/api/v1/requests/{req1['id']}/attachments/multipart/abort",
        headers=headers,
        json={"key": init_abort["key"], "upload_id": init_abort["upload_id"]},
    )
    assert abort_res.status_code == 204
    assert (init_abort["key"], init_abort["upload_id"]) in fake_s3.aborted
    artifact_service.reset_bucket_probe()


async def test_document_parser_docx_xlsx_pdf_and_xxe_zipbomb_guards(
    client, make_headers, monkeypatch
):
    from app.services.document_parser import extract_document_preview

    # 1. Word (.docx) 段落与表格解析
    docx_bytes = _make_docx_bytes("核心架构改造总体方案", "季度营收 1200 万")
    docx_text = extract_document_preview(
        "plan.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        docx_bytes,
    )
    assert docx_text is not None
    assert "核心架构改造总体方案" in docx_text
    assert "季度营收 1200 万" in docx_text

    # 2. Excel (.xlsx) 共享字符串与单元格解析
    xlsx_bytes = _make_xlsx_bytes()
    xlsx_text = extract_document_preview(
        "metrics.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        xlsx_bytes,
    )
    assert xlsx_text is not None
    assert "指标名称" in xlsx_text
    assert "核心转化" in xlsx_text
    assert "98.5" in xlsx_text

    # 3. PDF (.pdf) 文本流解析
    pdf_bytes = _make_simple_pdf_bytes("Annual Security Audit Passed")
    pdf_text = extract_document_preview("audit.pdf", "application/pdf", pdf_bytes)
    assert pdf_text is not None
    assert "Annual Security Audit Passed" in pdf_text

    # 4. XXE 实体注入防护
    xxe_buf = io.BytesIO()
    xxe_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(xxe_buf, "w") as zf:
        zf.writestr("word/document.xml", xxe_xml)
    assert (
        extract_document_preview(
            "evil.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            xxe_buf.getvalue(),
        )
        is None
    )

    # 5. Zip Bomb 超解压阈值拦截
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "word/document.xml",
            "<w:document>" + ("A" * (18 * 1024 * 1024)) + "</w:document>",
        )
    assert (
        extract_document_preview(
            "bomb.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            bomb_buf.getvalue(),
        )
        is None
    )

    # 6. 在线附件预览 API 端点验证
    headers = await make_headers(role="member")
    req = (
        await client.post(
            "/api/v1/requests", headers=headers, json={"title": "文档预览需求"}
        )
    ).json()
    fake_key = f"attachments/{req['id']}/test-plan.docx"

    class _PreviewMinio:
        def bucket_exists(self, _b: str) -> bool:
            return True

        def _create_multipart_upload(self, _b: str, _k: str, _h: dict) -> str:
            return "u1"

        def get_presigned_url(self, *a, **kw) -> str:
            return "http://minio.local/put"

        def _complete_multipart_upload(self, *a, **kw):
            return SimpleNamespace(object_name=fake_key)

        def stat_object(self, _b: str, _k: str):
            return SimpleNamespace(size=len(docx_bytes))

        def get_object(self, _b: str, _k: str):
            return SimpleNamespace(
                read=lambda n=-1: docx_bytes[:n] if n >= 0 else docx_bytes,
                close=lambda: None,
                release_conn=lambda: None,
            )

    artifact_service.reset_bucket_probe()
    monkeypatch.setattr(
        "app.services.artifact_service.Minio", lambda *a, **kw: _PreviewMinio()
    )
    await client.post(
        f"/api/v1/requests/{req['id']}/attachments/multipart/complete",
        headers=headers,
        json={
            "key": fake_key,
            "upload_id": "u1",
            "filename": "plan.docx",
            "size": len(docx_bytes),
            "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "parts": [{"part_number": 1, "etag": "e1"}],
        },
    )
    prev_res = await client.get(
        f"/api/v1/requests/{req['id']}/attachments/preview",
        headers=headers,
        params={"key": fake_key},
    )
    assert prev_res.status_code == 200, prev_res.text
    assert "核心架构改造总体方案" in prev_res.json()["content"]
    artifact_service.reset_bucket_probe()
