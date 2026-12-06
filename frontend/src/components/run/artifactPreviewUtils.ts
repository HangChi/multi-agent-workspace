/**
 * 制品在线预览纯逻辑工具（030）：类型判定与 RFC-4180 CSV/TSV 解析。
 * 拆分为独立 TS 模块以符合 Vite React Fast Refresh 规范。
 */

const PREVIEWABLE_EXTS = new Set([
  '.png',
  '.jpg',
  '.jpeg',
  '.webp',
  '.gif',
  '.svg',
  '.md',
  '.markdown',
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
  'application/json',
  'application/xml',
  'application/javascript',
  'application/x-yaml',
  'application/yaml',
  'application/sql',
  'application/csv',
])

export function isPreviewableArtifact(filename: string, mimeType?: string | null): boolean {
  const lowerName = filename.toLowerCase()
  const dotIdx = lowerName.lastIndexOf('.')
  const ext = dotIdx >= 0 ? lowerName.slice(dotIdx) : ''
  if (PREVIEWABLE_EXTS.has(ext)) return true

  const mime = (mimeType ?? '').toLowerCase().split(';', 1)[0].trim()
  if (!mime) return false
  return mime.startsWith('text/') || PREVIEWABLE_MIMES.has(mime)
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
