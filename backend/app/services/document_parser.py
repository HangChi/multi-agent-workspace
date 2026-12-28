"""安全轻量办公文档文本提取器（038 / 050）：支持 .docx / .xlsx / .pptx / .pdf 与纯文本。

安全边界：
1. 防压缩炸弹（Zip Bomb）：检查 ZIP 成员数（≤ 500）及解压总体积（≤ 16MB），超限立即放弃返回 None。
2. 防 XML 外部实体注入（XXE / Billion Laughs）：解析任何 XML 字节流前强制拒绝含
   `<!DOCTYPE` 或 `<!ENTITY` 声明的载荷。
3. 纯 Python 受界提取，不调宿主外部二进制进程，输出严格截断至 `max_chars`；
   PDF 支持 ToUnicode CMap（beginbfchar / beginbfrange）还原中文字符，并区分加密、扫描件与损坏原因。
"""

from __future__ import annotations

import base64
import io
import os
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass

_MAX_ZIP_UNCOMPRESSED_BYTES = 16 * 1024 * 1024
_MAX_ZIP_ENTRIES = 500
_MAX_PPTX_SLIDES = 100
_MAX_PDF_PAGES = 50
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
_PDF_ENCRYPT_RE = re.compile(rb"/Encrypt(?:\s+\d+\s+\d+\s+R|\s*<<)")
_PDF_IMAGE_RE = re.compile(rb"/Subtype\s*/Image\b|/Im\d*\s+Do\b")
_CMAP_BFCHAR_BLOCK_RE = re.compile(rb"beginbfchar(.*?)endbfchar", re.DOTALL)
_CMAP_BFCHAR_PAIR_RE = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_CMAP_BFRANGE_BLOCK_RE = re.compile(rb"beginbfrange(.*?)endbfrange", re.DOTALL)
_CMAP_BFRANGE_ENTRY_RE = re.compile(
    rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:\[(.*?)\]|<([0-9A-Fa-f]+)>)",
    re.DOTALL,
)
_CMAP_HEX_RE = re.compile(rb"<([0-9A-Fa-f]+)>")
_PPTX_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")

_DOCX_MIMES = frozenset(
    {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
)
_XLSX_MIMES = frozenset(
    {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
)
_PPTX_MIMES = frozenset(
    {"application/vnd.openxmlformats-officedocument.presentationml.presentation"}
)


@dataclass(frozen=True)
class DocumentExtractResult:
    """结构化文档解析结果：保留提取文本、格式分类、失败原因与截断状态。"""

    text: str | None
    format: str
    reason: str | None = None
    truncated: bool = False


def format_extract_error(result: DocumentExtractResult) -> str:
    """将结构化解析失败原因转为面向用户的清晰可读提示。"""
    if result.reason == "encrypted":
        return "该 PDF 文档已加密受保护，请先解除密码后再上传"
    if result.reason == "image_only":
        return (
            "该 PDF 未包含可提取文本层（可能为纯图片扫描件），"
            "建议先 OCR 识别或转为文本格式后上传"
        )
    if result.reason == "corrupted":
        return "文档内容损坏或触发安全保护（压缩包超限/非法 XML），无法解析"
    return "无法解析该文件内容，请上传 PDF / Docx / XLSX / PPTX / Markdown / TXT / CSV 文件"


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


def _extract_docx(data: bytes, max_chars: int) -> tuple[str | None, bool, str | None]:
    zf = _open_safe_zip(data)
    if zf is None:
        return None, False, "corrupted"
    try:
        if "word/document.xml" not in zf.namelist():
            return None, False, "corrupted"
        raw = zf.read("word/document.xml")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None, False, "corrupted"
    finally:
        zf.close()

    root = _safe_parse_xml(raw)
    if root is None:
        return None, False, "corrupted"

    body = next((child for child in root if _local_tag(child.tag) == "body"), root)
    lines: list[str] = []
    char_count = 0
    truncated = False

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
        if char_count > max_chars:
            truncated = True
            break

    merged = "\n".join(lines).strip()
    if not merged:
        return None, False, "corrupted"
    if len(merged) > max_chars:
        truncated = True
    return merged[:max_chars], truncated, None


def _extract_xlsx(data: bytes, max_chars: int) -> tuple[str | None, bool, str | None]:
    zf = _open_safe_zip(data)
    if zf is None:
        return None, False, "corrupted"
    try:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _safe_parse_xml(zf.read("xl/sharedStrings.xml"))
            if ss_root is None:
                return None, False, "corrupted"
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
            return None, False, "corrupted"

        lines: list[str] = []
        char_count = 0
        truncated = False
        for s_idx, s_name in enumerate(sheet_names[:5], start=1):
            ws_root = _safe_parse_xml(zf.read(s_name))
            if ws_root is None:
                return None, False, "corrupted"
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
                if char_count > max_chars:
                    truncated = True
                    break
            if truncated:
                break
        merged = "\n".join(lines).strip()
        if not merged:
            return None, False, "corrupted"
        if len(merged) > max_chars:
            truncated = True
        return merged[:max_chars], truncated, None
    except (KeyError, OSError, zipfile.BadZipFile):
        return None, False, "corrupted"
    finally:
        zf.close()


def _extract_pptx_element_lines(elem: ET.Element, out: list[str]) -> None:
    """递归遍历幻灯片节点：表格格式化为 `col1 | col2`，段落（含组合图形）提取文本行。"""
    tag = _local_tag(elem.tag)
    if tag == "tbl":
        for tr in elem:
            if _local_tag(tr.tag) != "tr":
                continue
            cells: list[str] = []
            for tc in tr:
                if _local_tag(tc.tag) != "tc":
                    continue
                cell_parts: list[str] = []
                for node in tc.iter():
                    if _local_tag(node.tag) == "t" and node.text:
                        cell_parts.append(node.text)
                cells.append("".join(cell_parts).strip())
            if any(cells):
                out.append(" | ".join(cells))
        return

    if tag == "txBody":
        for p in elem:
            if _local_tag(p.tag) != "p":
                continue
            para = "".join(
                node.text
                for node in p.iter()
                if _local_tag(node.tag) == "t" and node.text
            ).strip()
            if para:
                out.append(para)
        return

    for child in elem:
        _extract_pptx_element_lines(child, out)


def _extract_pptx(data: bytes, max_chars: int) -> tuple[str | None, bool, str | None]:
    """安全解析 .pptx 演示文稿：按幻灯片序号提取标题、段落、组合图形、表格与演讲者备注。"""
    zf = _open_safe_zip(data)
    if zf is None:
        return None, False, "corrupted"
    try:
        names = set(zf.namelist())
        slide_entries: list[tuple[int, str]] = []
        for name in names:
            m = _PPTX_SLIDE_RE.match(name)
            if m:
                slide_entries.append((int(m.group(1)), name))
        slide_entries.sort(key=lambda item: item[0])
        if not slide_entries:
            return None, False, "corrupted"

        blocks: list[str] = []
        char_count = 0
        truncated = False

        for slide_num, slide_path in slide_entries[:_MAX_PPTX_SLIDES]:
            slide_root = _safe_parse_xml(zf.read(slide_path))
            if slide_root is None:
                return None, False, "corrupted"

            slide_lines: list[str] = []
            _extract_pptx_element_lines(slide_root, slide_lines)

            note_path = f"ppt/notesSlides/notesSlide{slide_num}.xml"
            note_lines: list[str] = []
            if note_path in names:
                note_root = _safe_parse_xml(zf.read(note_path))
                if note_root is None:
                    return None, False, "corrupted"
                _extract_pptx_element_lines(note_root, note_lines)
                # 过滤常见纯页码占位行
                note_lines = [ln for ln in note_lines if ln != str(slide_num)]

            if slide_lines or note_lines:
                section_parts = [f"[Slide {slide_num}]", *slide_lines]
                if note_lines:
                    section_parts.append("[Notes]")
                    section_parts.extend(note_lines)
                block = "\n".join(section_parts)
                blocks.append(block)
                char_count += len(block) + 2
                if char_count > max_chars:
                    truncated = True
                    break

        if len(slide_entries) > _MAX_PPTX_SLIDES:
            truncated = True

        merged = "\n\n".join(blocks).strip()
        if not merged:
            return None, False, "corrupted"
        if len(merged) > max_chars:
            truncated = True
        return merged[:max_chars], truncated, None
    except (KeyError, OSError, zipfile.BadZipFile):
        return None, False, "corrupted"
    finally:
        zf.close()


def _hex_to_unicode(hex_bytes: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", hex_bytes)
    if not cleaned:
        return ""
    if len(cleaned) % 2 == 1:
        cleaned = b"0" + cleaned
    try:
        raw = bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return ""
    if not raw:
        return ""
    if len(raw) >= 2 and len(raw) % 2 == 0:
        try:
            return raw.decode("utf-16-be")
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1", errors="replace")


def _parse_tounicode_cmap(stream_bytes: bytes) -> dict[bytes, str]:
    """解析 PDF ToUnicode CMap 流（beginbfchar / beginbfrange）返回字节键到 Unicode 字符串的映射。"""
    if b"begincmap" not in stream_bytes and b"beginbf" not in stream_bytes:
        return {}
    mapping: dict[bytes, str] = {}

    for block_match in _CMAP_BFCHAR_BLOCK_RE.finditer(stream_bytes):
        block = block_match.group(1)
        for pair in _CMAP_BFCHAR_PAIR_RE.finditer(block):
            src_hex, dst_hex = pair.group(1), pair.group(2)
            if len(src_hex) % 2 == 1:
                src_hex = b"0" + src_hex
            try:
                src_key = bytes.fromhex(src_hex.decode("ascii"))
            except ValueError:
                continue
            dst_str = _hex_to_unicode(dst_hex)
            if src_key and dst_str:
                mapping[src_key] = dst_str

    for block_match in _CMAP_BFRANGE_BLOCK_RE.finditer(stream_bytes):
        block = block_match.group(1)
        for entry in _CMAP_BFRANGE_ENTRY_RE.finditer(block):
            start_hex, end_hex = entry.group(1), entry.group(2)
            arr_body, dst_hex = entry.group(3), entry.group(4)
            if len(start_hex) % 2 == 1:
                start_hex = b"0" + start_hex
            if len(end_hex) % 2 == 1:
                end_hex = b"0" + end_hex
            key_len = max(len(start_hex), len(end_hex)) // 2
            try:
                start_int = int(start_hex, 16)
                end_int = int(end_hex, 16)
            except ValueError:
                continue
            if end_int < start_int or (end_int - start_int) > 4096:
                continue

            if arr_body is not None:
                items = [m.group(1) for m in _CMAP_HEX_RE.finditer(arr_body)]
                for offset, item_hex in enumerate(items):
                    code = start_int + offset
                    if code > end_int:
                        break
                    dst_str = _hex_to_unicode(item_hex)
                    if dst_str:
                        mapping[code.to_bytes(key_len, "big")] = dst_str
            elif dst_hex is not None:
                dst_len = max(2, (len(dst_hex) + 1) // 2)
                try:
                    dst_start = int(dst_hex, 16)
                except ValueError:
                    continue
                for offset in range(end_int - start_int + 1):
                    code = start_int + offset
                    target_val = dst_start + offset
                    try:
                        dst_bytes = target_val.to_bytes(dst_len, "big")
                        dst_str = dst_bytes.decode("utf-16-be")
                    except (OverflowError, UnicodeDecodeError):
                        continue
                    mapping[code.to_bytes(key_len, "big")] = dst_str

    return mapping


def _decode_with_cmap(raw: bytes, cmap: dict[bytes, str]) -> str | None:
    """尝试使用 ToUnicode CMap 解码字节串（优先匹配 2 字节 CID，再回退 1 字节编码）。"""
    if not raw or not cmap:
        return None
    out: list[str] = []
    idx = 0
    matched = 0
    n = len(raw)
    while idx < n:
        if idx + 2 <= n and raw[idx : idx + 2] in cmap:
            out.append(cmap[raw[idx : idx + 2]])
            idx += 2
            matched += 2
        elif raw[idx : idx + 1] in cmap:
            out.append(cmap[raw[idx : idx + 1]])
            idx += 1
            matched += 1
        else:
            idx += 1
    if matched == 0 or matched < n // 2:
        return None
    return "".join(out)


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


def _decode_pdf_hex(raw_hex: bytes, cmap: dict[bytes, str] | None = None) -> str:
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
    if cmap:
        mapped = _decode_with_cmap(data, cmap)
        if mapped:
            return mapped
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


def _decompress_pdf_stream(stream_bytes: bytes) -> bytes:
    """尝试解码 PDF 流（支持 FlateDecode 与 ASCII85Decode，失败返回原字节）。"""
    candidate = stream_bytes
    stripped = stream_bytes.strip()
    if stripped.endswith(b"~>"):
        try:
            candidate = base64.a85decode(stripped, adobe=True)
        except ValueError:
            candidate = stream_bytes

    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            decomp = zlib.decompressobj(wbits)
            out = decomp.decompress(candidate, _MAX_ZIP_UNCOMPRESSED_BYTES)
            if out:
                return out
        except zlib.error:
            continue
    return candidate


def _extract_pdf_detail(
    data: bytes, max_chars: int
) -> tuple[str | None, bool, str | None]:
    if not data or not data.lstrip().startswith(b"%PDF"):
        return None, False, "corrupted"

    if _PDF_ENCRYPT_RE.search(data):
        return None, False, "encrypted"

    # 若运行环境已安装 pypdf 则优先走完整页面提取
    try:
        import pypdf  # type: ignore[import-not-found]

        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return None, False, "encrypted"
        chunks: list[str] = []
        total = 0
        truncated = len(reader.pages) > _MAX_PDF_PAGES
        for page in reader.pages[:_MAX_PDF_PAGES]:
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(txt)
                total += len(txt)
            if total > max_chars:
                truncated = True
                break
        joined = "\n\n".join(chunks).strip()
        if joined:
            if len(joined) > max_chars:
                truncated = True
            return joined[:max_chars], truncated, None
    except ImportError:
        pass
    except Exception:  # noqa: BLE001, S110 - pypdf 解析异常时降级走内置安全流解析
        pass

    decoded_streams: list[bytes] = []
    cmap: dict[bytes, str] = {}
    for match in _PDF_STREAM_RE.finditer(data):
        stream_bytes = match.group(1)
        if len(stream_bytes) > 4 * 1024 * 1024:
            continue
        decoded = _decompress_pdf_stream(stream_bytes)
        decoded_streams.append(decoded)
        parsed_map = _parse_tounicode_cmap(decoded)
        if parsed_map:
            cmap.update(parsed_map)

    pieces: list[str] = []
    char_count = 0
    truncated = False
    for decoded_stream in decoded_streams:
        if b"begincmap" in decoded_stream:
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
                seg = _decode_pdf_hex(hex_body, cmap=cmap).strip()
                if seg:
                    pieces.append(seg)
                    char_count += len(seg)
            elif array_body is not None:
                parts: list[str] = []
                for m in _PDF_INNER_ITEM_RE.finditer(array_body):
                    if m.group(1) is not None:
                        parts.append(_decode_pdf_escaped(m.group(1)))
                    elif m.group(2) is not None:
                        parts.append(_decode_pdf_hex(m.group(2), cmap=cmap))
                sub = "".join(parts).strip()
                if sub:
                    pieces.append(sub)
                    char_count += len(sub)
            if char_count > max_chars:
                truncated = True
                break
        if truncated:
            break

    merged = "\n".join(pieces).strip()
    if merged:
        if len(merged) > max_chars:
            truncated = True
        return merged[:max_chars], truncated, None

    if _PDF_IMAGE_RE.search(data) or any(
        _PDF_IMAGE_RE.search(s) for s in decoded_streams
    ):
        return None, False, "image_only"
    return None, False, "corrupted"


def extract_document_detail(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_chars: int = 8000,
) -> DocumentExtractResult:
    """按扩展名或 MIME 安全提取办公文档（.docx / .xlsx / .pptx / .pdf）并返回结构化诊断。"""
    if not data or max_chars <= 0:
        return DocumentExtractResult(text=None, format="unknown", reason="corrupted")
    lowered_mime = (mime or "").lower().split(";", 1)[0].strip()
    _, ext = os.path.splitext((filename or "").lower())

    if ext == ".docx" or lowered_mime in _DOCX_MIMES:
        text, truncated, reason = _extract_docx(data, max_chars)
        return DocumentExtractResult(
            text=text, format="docx", reason=reason, truncated=truncated
        )
    if ext == ".xlsx" or lowered_mime in _XLSX_MIMES:
        text, truncated, reason = _extract_xlsx(data, max_chars)
        return DocumentExtractResult(
            text=text, format="xlsx", reason=reason, truncated=truncated
        )
    if ext == ".pptx" or lowered_mime in _PPTX_MIMES:
        text, truncated, reason = _extract_pptx(data, max_chars)
        return DocumentExtractResult(
            text=text, format="pptx", reason=reason, truncated=truncated
        )
    if ext == ".pdf" or lowered_mime == "application/pdf":
        text, truncated, reason = _extract_pdf_detail(data, max_chars)
        return DocumentExtractResult(
            text=text, format="pdf", reason=reason, truncated=truncated
        )
    return DocumentExtractResult(text=None, format="unknown", reason="unsupported")


def extract_document_preview(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_chars: int = 8000,
) -> str | None:
    """按扩展名或 MIME 安全提取办公文档（.docx / .xlsx / .pptx / .pdf）文本摘要。"""
    return extract_document_detail(filename, mime, data, max_chars=max_chars).text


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


def extract_knowledge_detail(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_chars: int = 200_000,
) -> DocumentExtractResult:
    """面向知识库入库的多格式文本提取：支持 PDF / Docx / XLSX / PPTX / Markdown / TXT / CSV / JSON / YAML。"""
    if not data or max_chars <= 0:
        return DocumentExtractResult(text=None, format="unknown", reason="corrupted")

    office = extract_document_detail(filename, mime, data, max_chars=max_chars)
    if office.format != "unknown":
        return office

    lowered_mime = (mime or "").lower().split(";", 1)[0].strip()
    _, ext = os.path.splitext((filename or "").lower())
    if ext not in _TEXT_EXTENSIONS and lowered_mime not in _TEXT_MIMES:
        return DocumentExtractResult(text=None, format="unknown", reason="unsupported")

    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding).strip()
            if not text:
                return DocumentExtractResult(
                    text=None, format="text", reason="corrupted"
                )
            return DocumentExtractResult(
                text=text[:max_chars],
                format="text",
                reason=None,
                truncated=len(text) > max_chars,
            )
        except UnicodeDecodeError:
            continue
    decoded = data.decode("utf-8", errors="replace").strip()
    if not decoded:
        return DocumentExtractResult(text=None, format="text", reason="corrupted")
    return DocumentExtractResult(
        text=decoded[:max_chars],
        format="text",
        reason=None,
        truncated=len(decoded) > max_chars,
    )


def extract_knowledge_text(
    filename: str,
    mime: str,
    data: bytes,
    *,
    max_chars: int = 200_000,
) -> str | None:
    """面向知识库入库的多格式文本提取（兼容旧调用方，返回纯文本或 None）。"""
    return extract_knowledge_detail(filename, mime, data, max_chars=max_chars).text
