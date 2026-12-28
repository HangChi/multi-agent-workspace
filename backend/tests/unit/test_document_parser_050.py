"""050 办公文档解析增强单元测试（TDD）：中文 ToUnicode CMap PDF、PPTX、加密/扫描件提示与安全防护。"""

from __future__ import annotations

import io
import zipfile
import zlib

from app.core.config import settings
from app.services import document_parser


def _make_pptx(
    slides: list[str],
    *,
    notes: dict[int, str] | None = None,
    extra_entries: dict[str, bytes] | None = None,
) -> bytes:
    """构造最小有效 PPTX 压缩包，支持多页幻灯片、演讲者备注及自定义条目。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        for idx, xml_body in enumerate(slides, start=1):
            zf.writestr(f"ppt/slides/slide{idx}.xml", xml_body.encode("utf-8"))
        for idx, note_xml in (notes or {}).items():
            zf.writestr(
                f"ppt/notesSlides/notesSlide{idx}.xml", note_xml.encode("utf-8")
            )
        for name, raw in (extra_entries or {}).items():
            zf.writestr(name, raw)
    return buf.getvalue()


def _make_cmap_pdf() -> bytes:
    """构造含 ToUnicode CMap（beginbfchar + beginbfrange）的中文压缩流 PDF。"""
    # 映射：0001 -> 中(4E2D), 0002 -> 文(6587), 0010..0012 -> A(0041)..C(0043)
    # 数组范围：0020..0021 -> [报(62A5) 告(544A)]
    cmap_stream = (
        b"/CIDInit /ProcSet findresource begin\n"
        b"12 dict begin\n"
        b"begincmap\n"
        b"2 beginbfchar\n"
        b"<0001> <4E2D>\n"
        b"<0002> <6587>\n"
        b"endbfchar\n"
        b"2 beginbfrange\n"
        b"<0010> <0012> <0041>\n"
        b"<0020> <0021> [<62A5> <544A>]\n"
        b"endbfrange\n"
        b"endcmap\n"
    )
    content_stream = (
        b"BT /F1 12 Tf (<0001>) Tj <0001000200200021> Tj [<0010> -20 <00110012>] TJ ET"
    )
    comp_cmap = zlib.compress(cmap_stream)
    comp_content = zlib.compress(content_stream)
    return (
        b"%PDF-1.7\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Count 1 /Kids [3 0 R] >> endobj\n"
        b"3 0 obj << /Type /Page /Contents 5 0 R >> endobj\n"
        b"4 0 obj << /Filter /FlateDecode >>\nstream\n"
        + comp_cmap
        + b"\nendstream\nendobj\n"
        b"5 0 obj << /Filter /FlateDecode >>\nstream\n"
        + comp_content
        + b"\nendstream\nendobj\n"
        b"%%EOF\n"
    )


def _make_encrypted_pdf() -> bytes:
    return (
        b"%PDF-1.7\n"
        b"1 0 obj << /Type /Catalog >> endobj\n"
        b"trailer << /Root 1 0 R /Encrypt 2 0 R >>\n"
        b"%%EOF\n"
    )


def _make_image_only_pdf() -> bytes:
    # 仅含图片绘制指令 /Im0 Do，无任何文本操作符
    content = zlib.compress(b"q 600 0 0 800 0 0 cm /Im0 Do Q")
    return (
        b"%PDF-1.7\n"
        b"1 0 obj << /Type /XObject /Subtype /Image /Width 600 /Height 800 >> endobj\n"
        b"2 0 obj << /Filter /FlateDecode >>\nstream\n"
        + content
        + b"\nendstream\nendobj\n"
        b"%%EOF\n"
    )


def test_pdf_tounicode_cmap_chinese_extraction() -> None:
    pdf_bytes = _make_cmap_pdf()
    detail = document_parser.extract_document_detail(
        "quarterly.pdf", "application/pdf", pdf_bytes
    )
    assert detail.format == "pdf"
    assert detail.reason is None
    assert detail.text is not None
    assert "中文报告" in detail.text
    assert "ABC" in detail.text


def test_pdf_encrypted_reports_clear_reason() -> None:
    detail = document_parser.extract_document_detail(
        "secret.pdf", "application/pdf", _make_encrypted_pdf()
    )
    assert detail.text is None
    assert detail.format == "pdf"
    assert detail.reason == "encrypted"
    assert "加密" in document_parser.format_extract_error(detail)


def test_pdf_image_only_scan_reports_image_only_reason() -> None:
    detail = document_parser.extract_document_detail(
        "scanned.pdf", "application/pdf", _make_image_only_pdf()
    )
    assert detail.text is None
    assert detail.format == "pdf"
    assert detail.reason == "image_only"
    msg = document_parser.format_extract_error(detail)
    assert "扫描件" in msg or "文本层" in msg


def test_pptx_multislide_table_group_shape_and_notes() -> None:
    slide1 = (
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<p:cSld><p:spTree>"
        "<p:sp><p:txBody><a:p><a:r><a:t>2026 年度架构评审</a:t></a:r></a:p></p:txBody></p:sp>"
        "<p:grpSp><p:sp><p:txBody><a:p><a:r><a:t>组合图形要点</a:t></a:r></a:p></p:txBody></p:sp></p:grpSp>"
        "</p:spTree></p:cSld></p:sld>"
    )
    slide2 = (
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<p:cSld><p:spTree>"
        "<p:graphicFrame><a:graphic><a:graphicData><a:tbl>"
        "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>模块</a:t></a:r></a:p></a:txBody></a:tc>"
        "<a:tc><a:txBody><a:p><a:r><a:t>状态</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
        "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>知识库</a:t></a:r></a:p></a:txBody></a:tc>"
        "<a:tc><a:txBody><a:p><a:r><a:t>已上线</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
        "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
        "</p:spTree></p:cSld></p:sld>"
    )
    note1 = (
        '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<p:cSld><p:spTree>"
        "<p:sp><p:txBody><a:p><a:r><a:t>演讲备注：重点强调安全边界</a:t></a:r></a:p></p:txBody></p:sp>"
        "</p:spTree></p:cSld></p:notes>"
    )
    pptx_bytes = _make_pptx([slide1, slide2], notes={1: note1})
    mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

    detail = document_parser.extract_knowledge_detail("review.pptx", mime, pptx_bytes)
    assert detail.format == "pptx"
    assert detail.reason is None
    assert detail.text is not None
    assert "[Slide 1]" in detail.text
    assert "2026 年度架构评审" in detail.text
    assert "组合图形要点" in detail.text
    assert "演讲备注：重点强调安全边界" in detail.text
    assert "[Slide 2]" in detail.text
    assert "模块 | 状态" in detail.text
    assert "知识库 | 已上线" in detail.text
    assert detail.text.index("[Slide 1]") < detail.text.index("[Slide 2]")


def test_pptx_security_blocks_xxe_and_zip_bomb() -> None:
    xxe_slide = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld><p:spTree><p:sp><p:txBody><p:t>&xxe;</p:t></p:txBody></p:sp></p:spTree></p:cSld>"
        "</p:sld>"
    )
    xxe_bytes = _make_pptx([xxe_slide])
    detail = document_parser.extract_document_detail("evil.pptx", "", xxe_bytes)
    assert detail.text is None
    assert detail.reason == "corrupted"

    # 超过 500 个条目的压缩炸弹
    extra = {f"junk/{i}.txt": b"x" for i in range(520)}
    bomb_bytes = _make_pptx([], extra_entries=extra)
    bomb_detail = document_parser.extract_document_detail("bomb.pptx", "", bomb_bytes)
    assert bomb_detail.text is None
    assert bomb_detail.reason == "corrupted"


def test_pptx_truncation_and_mime_allowlist() -> None:
    long_text = "演示内容" * 400
    slide = (
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{long_text}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    )
    pptx_bytes = _make_pptx([slide])
    detail = document_parser.extract_document_detail(
        "long.pptx", "", pptx_bytes, max_chars=80
    )
    assert detail.text is not None
    assert len(detail.text) <= 80
    assert detail.truncated is True

    assert (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        in settings.allowed_attachment_type_list
    )


def test_corrupted_pdf_returns_corrupted_without_raising() -> None:
    detail = document_parser.extract_document_detail(
        "broken.pdf", "application/pdf", b"%PDF-1.7\nnot a valid stream\x00\xff"
    )
    assert detail.text is None
    assert detail.reason == "corrupted"
