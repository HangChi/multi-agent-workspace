"""安全轻量办公文档文本提取器（038）：支持 .docx / .xlsx / .pdf 与纯文本预览。

安全边界：
1. 防压缩炸弹（Zip Bomb）：检查 ZIP 成员数（≤ 500）及解压总体积（≤ 16MB），超限立即放弃返回 None。
2. 防 XML 外部实体注入（XXE / Billion Laughs）：解析任何 XML 字节流前强制拒绝含
   `<!DOCTYPE` 或 `<!ENTITY` 声明的载荷。
3. 纯 Python 受界提取，不调宿主外部二进制进程，输出严格截断至 `max_chars`。
"""

from __future__ import annotations

import io
import os
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib

_MAX_ZIP_UNCOMPRESSED_BYTES = 16 * 1024 * 1024
_MAX_ZIP_ENTRIES = 500
_XXE_DECL_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_LITERAL_RE = re.compile(
    rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*(?:Tj|'|\"|\s+Tj)"
    rb"|<([0-9A-Fa-f\s]+)>\s*(?:Tj|')"
    rb"|\[(.*?)\]\s*TJ",
    re.DOTALL,
)
_PDF_INNER_ITEM_RE = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)|<([0-9A-Fa-f\s]+)>")
_PDF_OCTAL_RE = re.compile(rb"\\([0-7]{1,3})")

_DOCX_MIMES = frozenset(
    {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
)
_XLSX_MIMES = frozenset(
    {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
)


def _safe_parse_xml(raw_xml: bytes) -> ET.Element | None:
    if not raw_xml or len(raw_xml) > _MAX_ZIP_UNCOMPRESSED_BYTES:
        return None
    if _XXE_DECL_RE.search(raw_xml):
        return None
    try:
        return ET.fromstring(raw_xml)
    except ET.ParseError:
        return None


def _open_safe_zip(data: bytes) -> zipfile.ZipFile | None:
    if not data or len(data) > _MAX_ZIP_UNCOMPRESSED_BYTES * 4:
        return None
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return None
    infos = zf.infolist()
    if len(infos) > _MAX_ZIP_ENTRIES:
        zf.close()
        return None
    total_uncompressed = sum(max(0, info.file_size) for info in infos)
    if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
        zf.close()
        return None
    return zf


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _extract_docx(data: bytes, max_chars: int) -> str | None:
    zf = _open_safe_zip(data)
    if zf is None:
        return None
    try:
        if "word/document.xml" not in zf.namelist():
            return None
        raw = zf.read("word/document.xml")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    finally:
        zf.close()

    root = _safe_parse_xml(raw)
    if root is None:
        return None

    body = next((child for child in root if _local_tag(child.tag) == "body"), root)
    lines: list[str] = []
    char_count = 0

    for elem in body:
        tag = _local_tag(elem.tag)
        if tag == "p":
            texts = [
                node.text
                for node in elem.iter()
                if _local_tag(node.tag) == "t" and node.text
            ]
            para = "".join(texts).strip()
            if para:
                lines.append(para)
                char_count += len(para)
        elif tag == "tbl":
            for tr in elem:
                if _local_tag(tr.tag) != "tr":
                    continue
                cells: list[str] = []
                for tc in tr:
                    if _local_tag(tc.tag) != "tc":
                        continue
                    cell_text = "".join(
                        node.text
                        for node in tc.iter()
                        if _local_tag(node.tag) == "t" and node.text
                    ).strip()
                    cells.append(cell_text)
                if any(cells):
                    row_str = " | ".join(cells)
                    lines.append(row_str)
                    char_count += len(row_str)
        if char_count >= max_chars:
            break

    merged = "\n".join(lines).strip()
    return merged[:max_chars] if merged else None


def _extract_xlsx(data: bytes, max_chars: int) -> str | None:
    zf = _open_safe_zip(data)
    if zf is None:
        return None
    try:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _safe_parse_xml(zf.read("xl/sharedStrings.xml"))
            if ss_root is None:
                return None
            for si in ss_root:
                if _local_tag(si.tag) == "si":
                    val = "".join(
                        node.text
                        for node in si.iter()
                        if _local_tag(node.tag) == "t" and node.text
                    )
                    shared_strings.append(val)

        sheet_names = sorted(
            n
            for n in names
            if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        if not sheet_names:
            return None

        lines: list[str] = []
        char_count = 0
        for s_idx, s_name in enumerate(sheet_names[:5], start=1):
            ws_root = _safe_parse_xml(zf.read(s_name))
            if ws_root is None:
                return None
            if len(sheet_names) > 1:
                lines.append(f"[Sheet {s_idx}]")
            for row in ws_root.iter():
                if _local_tag(row.tag) != "row":
                    continue
                row_vals: list[str] = []
                for cell in row:
                    if _local_tag(cell.tag) != "c":
                        continue
                    c_type = cell.attrib.get("t", "")
                    if c_type == "inlineStr":
                        txt = "".join(
                            node.text
                            for node in cell.iter()
                            if _local_tag(node.tag) == "t" and node.text
                        )
                        row_vals.append(txt.strip())
                    else:
                        v_el = next(
                            (ch for ch in cell if _local_tag(ch.tag) == "v"), None
                        )
                        raw_v = (v_el.text or "").strip() if v_el is not None else ""
                        if c_type == "s" and raw_v.isdigit():
                            idx = int(raw_v)
                            row_vals.append(
                                shared_strings[idx]
                                if 0 <= idx < len(shared_strings)
                                else raw_v
                            )
                        else:
                            row_vals.append(raw_v)
                if any(row_vals):
                    line = " | ".join(row_vals)
                    lines.append(line)
                    char_count += len(line)
                if char_count >= max_chars:
                    break
            if char_count >= max_chars:
                break
        merged = "\n".join(lines).strip()
        return merged[:max_chars] if merged else None
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    finally:
        zf.close()


def _decode_pdf_bytes(raw: bytes) -> str:
    """解码 PDF 原始字符串字节：优先识别 UTF-16BE BOM（中文/Unicode 常见），再回退 UTF-8 / Latin-1。"""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _decode_pdf_escaped(raw: bytes) -> str:
    cleaned = (
        raw.replace(rb"\n", b"\n")
        .replace(rb"\r", b"\r")
        .replace(rb"\t", b"\t")
        .replace(rb"\b", b"\b")
        .replace(rb"\f", b"\f")
        .replace(rb"\(", b"(")
        .replace(rb"\)", b")")
        .replace(rb"\\", b"\\")
    )
    cleaned = _PDF_OCTAL_RE.sub(
        lambda m: bytes([int(m.group(1), 8) & 0xFF]),
        cleaned,
    )
    return _decode_pdf_bytes(cleaned)


def _decode_pdf_hex(raw_hex: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", raw_hex)
    if not cleaned:
        return ""
    if len(cleaned) % 2 == 1:
        cleaned += b"0"
    try:
        data = bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return ""
    if not data:
        return ""
    if data.startswith((b"\xfe\xff", b"\xff\xfe")):
        return _decode_pdf_bytes(data)
    # 无 BOM 但长度偶数且含高字节（常见 CJK UTF-16BE Hex 编码）
    if len(data) >= 2 and len(data) % 2 == 0 and any(b >= 0x4E for b in data[::2]):
        try:
            decoded = data.decode("utf-16-be")
            if all(ch.isprintable() or ch in "\r\n\t" for ch in decoded):
                return decoded
        except UnicodeDecodeError:
            pass
    return _decode_pdf_bytes(data)


def _extract_pdf(data: bytes, max_chars: int) -> str | None:
    if not data or not data.lstrip().startswith(b"%PDF"):
        return None

    # 若运行环境已安装 pypdf 则优先走完整页面提取，否则走内置安全流式文本操作符解析
    try:
        import pypdf  # type: ignore[import-not-found]

        reader = pypdf.PdfReader(io.BytesIO(data))
        chunks: list[str] = []
        total = 0
        for page in reader.pages[:30]:
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(txt)
                total += len(txt)
            if total >= max_chars:
                break
        joined = "\n\n".join(chunks).strip()
        if joined:
            return joined[:max_chars]
    except Exception:  # noqa: BLE001, S110 - pypdf 未安装或加密 PDF 时降级走内置流解析
        pass

    pieces: list[str] = []
    char_count = 0
    for match in _PDF_STREAM_RE.finditer(data):
        stream_bytes = match.group(1)
        if len(stream_bytes) > 4 * 1024 * 1024:
            continue
        decoded_stream = stream_bytes
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                decomp = zlib.decompressobj(wbits)
                out = decomp.decompress(stream_bytes, _MAX_ZIP_UNCOMPRESSED_BYTES)
                if out:
                    decoded_stream = out
                    break
            except zlib.error:
                continue
        for op_match in _PDF_LITERAL_RE.finditer(decoded_stream):
            single, hex_body, array_body = (
                op_match.group(1),
                op_match.group(2),
                op_match.group(3),
            )
            if single is not None:
                seg = _decode_pdf_escaped(single).strip()
                if seg:
                    pieces.append(seg)
                    char_count += len(seg)
            elif hex_body is not None:
                seg = _decode_pdf_hex(hex_body).strip()
                if seg:
                    pieces.append(seg)
                    char_count += len(seg)
            elif array_body is not None:
                parts: list[str] = []
                for m in _PDF_INNER_ITEM_RE.finditer(array_body):
                    if m.group(1) is not None:
                        parts.append(_decode_pdf_escaped(m.group(1)))
                    elif m.group(2) is not None:
                        parts.append(_decode_pdf_hex(m.group(2)))
                sub = "".join(parts).strip()
                if sub:
                    pieces.append(sub)
                    char_count += len(sub)
            if char_count >= max_chars:
                break
        if char_count >= max_chars:
            break

    merged = "\n".join(pieces).strip()
    return merged[:max_chars] if merged else None


def extract_document_preview(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_chars: int = 8000,
) -> str | None:
    """按扩展名或 MIME 安全提取办公文档（.docx / .xlsx / .pdf）文本摘要。"""
    if not data or max_chars <= 0:
        return None
    lowered_mime = (mime or "").lower().split(";", 1)[0].strip()
    _, ext = os.path.splitext((filename or "").lower())

    if ext == ".docx" or lowered_mime in _DOCX_MIMES:
        return _extract_docx(data, max_chars)
    if ext == ".xlsx" or lowered_mime in _XLSX_MIMES:
        return _extract_xlsx(data, max_chars)
    if ext == ".pdf" or lowered_mime == "application/pdf":
        return _extract_pdf(data, max_chars)
    return None


_TEXT_EXTENSIONS = frozenset(
    {".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".log"}
)
_TEXT_MIMES = frozenset(
    {
        "text/plain",
        "text/markdown",
        "text/csv",
        "text/tab-separated-values",
        "application/json",
        "application/x-yaml",
        "text/yaml",
    }
)


def extract_knowledge_text(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_chars: int = 200_000,
) -> str | None:
    """面向知识库入库的多格式文本提取：支持 PDF / Docx / XLSX / Markdown / TXT / CSV / JSON / YAML。"""
    if not data or max_chars <= 0:
        return None
    office = extract_document_preview(filename, mime, data, max_chars=max_chars)
    if office:
        return office

    lowered_mime = (mime or "").lower().split(";", 1)[0].strip()
    _, ext = os.path.splitext((filename or "").lower())
    if ext not in _TEXT_EXTENSIONS and lowered_mime not in _TEXT_MIMES:
        return None

    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding).strip()
            return text[:max_chars] if text else None
        except UnicodeDecodeError:
            continue
    decoded = data.decode("utf-8", errors="replace").strip()
    return decoded[:max_chars] if decoded else None
