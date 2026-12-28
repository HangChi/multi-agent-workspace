/**
 * 制品在线预览纯逻辑工具（030 / 051）：
 * 类型判定、RFC-4180 CSV/TSV 解析、HTML/SVG 安全净化与纯离线 Mermaid SVG 渲染器。
 * 拆分为独立 TS 模块以符合 Vite React Fast Refresh 规范。
 */

const RASTER_IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif'])
const RASTER_IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])

const PREVIEWABLE_EXTS = new Set([
  '.png',
  '.jpg',
  '.jpeg',
  '.webp',
  '.gif',
  '.svg',
  '.md',
  '.markdown',
  '.mmd',
  '.mermaid',
  '.pdf',
  '.csv',
  '.tsv',
  '.json',
  '.jsonl',
  '.txt',
  '.log',
  '.py',
  '.sh',
  '.sql',
  '.yaml',
  '.yml',
  '.xml',
  '.html',
  '.htm',
  '.css',
  '.js',
  '.ts',
  '.tsx',
  '.ini',
  '.toml',
  '.cfg',
])

const PREVIEWABLE_MIMES = new Set([
  'image/png',
  'image/jpeg',
  'image/webp',
  'image/gif',
  'image/svg+xml',
  'application/pdf',
  'application/json',
  'application/xml',
  'application/javascript',
  'application/x-yaml',
  'application/yaml',
  'application/sql',
  'application/csv',
])

function getExt(filename: string): string {
  const lower = filename.toLowerCase()
  const idx = lower.lastIndexOf('.')
  return idx >= 0 ? lower.slice(idx) : ''
}

export function isRasterImageArtifact(filename: string, mimeType?: string | null): boolean {
  const ext = getExt(filename)
  const mime = (mimeType ?? '').toLowerCase().split(';', 1)[0].trim()
  return RASTER_IMAGE_MIMES.has(mime) || RASTER_IMAGE_EXTS.has(ext)
}

export function isPreviewableArtifact(filename: string, mimeType?: string | null): boolean {
  const ext = getExt(filename)
  if (PREVIEWABLE_EXTS.has(ext)) return true

  const mime = (mimeType ?? '').toLowerCase().split(';', 1)[0].trim()
  if (!mime) return false
  return mime.startsWith('text/') || PREVIEWABLE_MIMES.has(mime)
}

export type InteractivePreviewMode = 'html' | 'svg' | 'mermaid' | 'pdf' | null

export function detectInteractivePreviewMode(
  filename: string,
  kind?: string | null,
  mimeType?: string | null
): InteractivePreviewMode {
  const ext = getExt(filename)
  const mime = (mimeType ?? '').toLowerCase().split(';', 1)[0].trim()
  if (kind === 'pdf' || ext === '.pdf' || mime === 'application/pdf') return 'pdf'
  if (kind === 'mermaid' || ext === '.mmd' || ext === '.mermaid') return 'mermaid'
  if (ext === '.html' || ext === '.htm' || mime === 'text/html') return 'html'
  if (ext === '.svg' || mime === 'image/svg+xml') return 'svg'
  return null
}

/**
 * 静态净化将放入零权限 `<iframe sandbox="" srcDoc=...>` 的 HTML/SVG：
 * 纵深防御——即使浏览器层面已由 `sandbox=""` 物理禁脚本，仍提前剥离高危标签与事件处理器。
 */
export function sanitizeIsolatedHtml(raw: string): string {
  return raw
    .replace(
      /<\s*(?:script|iframe|object|embed|applet|meta|base)\b[^>]*>[\s\S]*?<\s*\/\s*(?:script|iframe|object|embed|applet)\s*>/gi,
      ''
    )
    .replace(/<\s*(?:script|iframe|object|embed|applet|meta|base)\b[^>]*\/?>/gi, '')
    .replace(/\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '')
    .replace(/(href|src|xlink:href)\s*=\s*(["'])\s*(?:javascript|vbscript):[^"']*\2/gi, '$1="#"')
}

export function buildIsolatedSvgDocument(rawSvg: string): string {
  const cleanSvg = sanitizeIsolatedHtml(rawSvg)
  return `<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  html, body { margin: 0; padding: 12px; background: #ffffff; display: flex; align-items: center; justify-content: center; min-height: 100%; box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
  svg { max-width: 100%; height: auto; }
</style>
</head>
<body>${cleanSvg}</body>
</html>`
}

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

interface DiagramNode {
  id: string
  label: string
}

interface DiagramEdge {
  from: string
  to: string
  label?: string
}

function parseNodeToken(raw: string): DiagramNode | null {
  const trimmed = raw.trim().replace(/;$/, '')
  if (!trimmed) return null
  // 匹配 A[Label] / A("Label") / A{Label} / A((Label)) / A
  const m = trimmed.match(
    /^([A-Za-z0-9_.-]+)(?:\s*(?:\[\((.*?)\)\]|\(\((.*?)\)\)|\[(.*?)\]|\((.*?)\)|\{(.*?)\}))?$/
  )
  if (!m) return null
  const id = m[1]
  const rawLabel = (m[2] ?? m[3] ?? m[4] ?? m[5] ?? m[6] ?? id).trim().replace(/^["']|["']$/g, '')
  return { id, label: rawLabel || id }
}

/**
 * 纯离线零 CDN Mermaid SVG 渲染器（051）：
 * 支持常见 `flowchart`/`graph`、`stateDiagram` 与 `sequenceDiagram`，复杂不支持语法返回 null 平滑回退源码。
 */
export function renderOfflineMermaidSvg(source: string): string | null {
  const lines = source
    .replace(/\r\n/g, '\n')
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !l.startsWith('%%'))
  if (lines.length === 0) return null

  const first = lines[0]

  // 1. sequenceDiagram 简化时序图渲染
  if (/^sequenceDiagram\b/i.test(first)) {
    const participants: string[] = []
    const participantSet = new Set<string>()
    const messages: { from: string; to: string; text: string; dashed: boolean }[] = []

    const addPart = (name: string) => {
      const clean = name.trim()
      if (clean && !participantSet.has(clean)) {
        participantSet.add(clean)
        participants.push(clean)
      }
    }

    for (const line of lines.slice(1)) {
      const pm = line.match(/^participant\s+([A-Za-z0-9_.\u4e00-\u9fa5-]+)/i)
      if (pm) {
        addPart(pm[1])
        continue
      }
      const mm = line.match(
        /^([A-Za-z0-9_.\u4e00-\u9fa5-]+)\s*(--?>>?|-x|--x)\s*([A-Za-z0-9_.\u4e00-\u9fa5-]+)\s*:\s*(.*)$/
      )
      if (mm) {
        addPart(mm[1])
        addPart(mm[3])
        messages.push({
          from: mm[1].trim(),
          to: mm[3].trim(),
          text: mm[4].trim(),
          dashed: mm[2].startsWith('--'),
        })
      }
    }
    if (participants.length === 0 || messages.length === 0) return null

    const colGap = 170
    const rowGap = 46
    const width = Math.max(420, participants.length * colGap + 60)
    const height = 100 + messages.length * rowGap
    const xOf = (name: string) => 90 + participants.indexOf(name) * colGap

    const partsSvg = participants
      .map((p) => {
        const x = xOf(p)
        return (
          `<line x1="${x}" y1="54" x2="${x}" y2="${height - 16}" stroke="#cbd5e1" stroke-dasharray="4 4" />` +
          `<rect x="${x - 62}" y="16" width="124" height="36" rx="8" fill="#f8fafc" stroke="#6366f1" stroke-width="1.5" />` +
          `<text x="${x}" y="39" text-anchor="middle" font-size="12" font-weight="600" fill="#0f172a">${escapeXml(p.slice(0, 18))}</text>`
        )
      })
      .join('')

    const msgsSvg = messages
      .map((m, i) => {
        const y = 84 + i * rowGap
        const x1 = xOf(m.from)
        const x2 = xOf(m.to)
        const mid = (x1 + x2) / 2
        const dash = m.dashed ? ' stroke-dasharray="5 3"' : ''
        return (
          `<line x1="${x1}" y1="${y}" x2="${x2}" y2="${y}" stroke="#334155" stroke-width="1.5"${dash} marker-end="url(#aw-arrow)" />` +
          `<text x="${mid}" y="${y - 7}" text-anchor="middle" font-size="11" fill="#334155">${escapeXml(m.text.slice(0, 32))}</text>`
        )
      })
      .join('')

    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}">
      <defs><marker id="aw-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#334155"/></marker></defs>
      ${partsSvg}${msgsSvg}
    </svg>`
  }

  // 2. flowchart / graph / stateDiagram 有向图渲染
  const isGraph = /^(?:flowchart|graph)\s+(TD|TB|LR|RL|BT)\b/i.exec(first)
  const isState = /^stateDiagram(?:-v2)?\b/i.test(first)
  if (!isGraph && !isState) return null

  const horizontal = isGraph
    ? isGraph[1].toUpperCase() === 'LR' || isGraph[1].toUpperCase() === 'RL'
    : false
  const nodesMap = new Map<string, DiagramNode>()
  const edges: DiagramEdge[] = []

  const upsertNode = (n: DiagramNode) => {
    const prev = nodesMap.get(n.id)
    if (!prev || (prev.label === prev.id && n.label !== n.id)) {
      nodesMap.set(n.id, n)
    }
  }

  for (const line of lines.slice(1)) {
    if (/^(?:subgraph|end|classDef|class|style|linkStyle|direction)\b/i.test(line)) continue
    const edgeMatch = line.match(/^(.+?)\s*(?:-->|-.->|==>|---)\s*(?:\|([^|]+)\|\s*)?(.+)$/)
    if (edgeMatch) {
      const src = parseNodeToken(edgeMatch[1].replace(/\[\*\]/g, 'START'))
      const dst = parseNodeToken(edgeMatch[3].replace(/\[\*\]/g, 'END'))
      if (src && dst) {
        upsertNode(src)
        upsertNode(dst)
        edges.push({ from: src.id, to: dst.id, label: edgeMatch[2]?.trim() })
      }
      continue
    }
    const solo = parseNodeToken(line)
    if (solo && solo.label !== solo.id) {
      upsertNode(solo)
    }
  }

  const nodes = Array.from(nodesMap.values())
  if (nodes.length === 0) return null

  // BFS 拓扑分层
  const indeg = new Map<string, number>(nodes.map((n) => [n.id, 0]))
  const adj = new Map<string, string[]>(nodes.map((n) => [n.id, []]))
  for (const e of edges) {
    adj.get(e.from)?.push(e.to)
    indeg.set(e.to, (indeg.get(e.to) ?? 0) + 1)
  }
  const level = new Map<string, number>()
  const queue = nodes.filter((n) => (indeg.get(n.id) ?? 0) === 0).map((n) => n.id)
  if (queue.length === 0) queue.push(nodes[0].id)
  for (const id of queue) level.set(id, 0)
  for (let i = 0; i < queue.length; i += 1) {
    const cur = queue[i]
    const lv = level.get(cur) ?? 0
    for (const nxt of adj.get(cur) ?? []) {
      if (!level.has(nxt)) {
        level.set(nxt, lv + 1)
        queue.push(nxt)
      }
    }
  }
  for (const n of nodes) {
    if (!level.has(n.id)) level.set(n.id, 0)
  }

  const layers = new Map<number, DiagramNode[]>()
  for (const n of nodes) {
    const lv = level.get(n.id) ?? 0
    const bucket = layers.get(lv) ?? []
    bucket.push(n)
    layers.set(lv, bucket)
  }

  const boxW = 148
  const boxH = 42
  const gapX = horizontal ? 200 : 180
  const gapY = horizontal ? 76 : 92
  const pos = new Map<string, { x: number; y: number }>()
  let maxX = 0
  let maxY = 0

  for (const [lv, bucket] of Array.from(layers.entries()).sort((a, b) => a[0] - b[0])) {
    bucket.forEach((node, idx) => {
      const x = horizontal ? 32 + lv * gapX : 32 + idx * gapX
      const y = horizontal ? 32 + idx * gapY : 32 + lv * gapY
      pos.set(node.id, { x, y })
      maxX = Math.max(maxX, x + boxW)
      maxY = Math.max(maxY, y + boxH)
    })
  }

  const width = Math.max(360, maxX + 36)
  const height = Math.max(140, maxY + 36)

  const edgesSvg = edges
    .map((e) => {
      const p1 = pos.get(e.from)
      const p2 = pos.get(e.to)
      if (!p1 || !p2) return ''
      const x1 = horizontal ? p1.x + boxW : p1.x + boxW / 2
      const y1 = horizontal ? p1.y + boxH / 2 : p1.y + boxH
      const x2 = horizontal ? p2.x : p2.x + boxW / 2
      const y2 = horizontal ? p2.y + boxH / 2 : p2.y
      const mx = (x1 + x2) / 2
      const my = (y1 + y2) / 2
      const lbl = e.label
        ? `<rect x="${mx - 34}" y="${my - 10}" width="68" height="18" rx="4" fill="#ffffff" stroke="#e2e8f0" /><text x="${mx}" y="${my + 3}" text-anchor="middle" font-size="10" fill="#475569">${escapeXml(e.label.slice(0, 14))}</text>`
        : ''
      return `<path d="M ${x1} ${y1} Q ${mx} ${y1}, ${x2} ${y2}" fill="none" stroke="#64748b" stroke-width="1.5" marker-end="url(#aw-mmd-arrow)" />${lbl}`
    })
    .join('')

  const nodesSvg = nodes
    .map((n) => {
      const p = pos.get(n.id)!
      return (
        `<rect x="${p.x}" y="${p.y}" width="${boxW}" height="${boxH}" rx="9" fill="#f8fafc" stroke="#4f46e5" stroke-width="1.5" />` +
        `<text x="${p.x + boxW / 2}" y="${p.y + boxH / 2 + 4}" text-anchor="middle" font-size="12" font-weight="600" fill="#0f172a">${escapeXml(n.label.slice(0, 18))}</text>`
      )
    })
    .join('')

  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}">
    <defs><marker id="aw-mmd-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b"/></marker></defs>
    ${edgesSvg}${nodesSvg}
  </svg>`
}

export interface ParsedTable {
  headers: string[]
  rows: string[][]
  totalRows: number
  truncatedRows: boolean
}

export function parseDelimitedTable(
  source: string,
  filename: string,
  maxRows = 200,
  maxCols = 40
): ParsedTable {
  const delimiter = filename.toLowerCase().endsWith('.tsv') ? '\t' : ','
  const normalized = source.replace(/\r\n/g, '\n').replace(/\r/g, '\n')

  const allRecords: string[][] = []
  let row: string[] = []
  let cell = ''
  let inQuotes = false

  for (let i = 0; i < normalized.length; i++) {
    const ch = normalized[i]
    if (inQuotes) {
      if (ch === '"') {
        if (normalized[i + 1] === '"') {
          cell += '"'
          i += 1
        } else {
          inQuotes = false
        }
      } else {
        cell += ch
      }
      continue
    }

    if (ch === '"') {
      inQuotes = true
    } else if (ch === delimiter) {
      row.push(cell)
      cell = ''
    } else if (ch === '\n') {
      row.push(cell)
      cell = ''
      if (row.length > 1 || row[0] !== '') {
        allRecords.push(row)
      }
      row = []
    } else {
      cell += ch
    }
  }
  if (cell !== '' || row.length > 0) {
    row.push(cell)
    if (row.length > 1 || row[0] !== '') {
      allRecords.push(row)
    }
  }

  if (allRecords.length === 0) {
    return { headers: [], rows: [], totalRows: 0, truncatedRows: false }
  }

  const headers = allRecords[0].slice(0, maxCols)
  const dataRecords = allRecords.slice(1)
  const visibleRows = dataRecords.slice(0, maxRows).map((r) => r.slice(0, maxCols))
  return {
    headers,
    rows: visibleRows,
    totalRows: dataRecords.length,
    truncatedRows: dataRecords.length > maxRows,
  }
}

export function formatPrettyJson(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
}
