/**
 * MCP 外部工具服务器注册校验与参数解析辅助（032，收口 024 stdio 前端管理界面）。
 *
 * 与后端 `app/executors/stdio_mcp_client.py` / `app/executors/stdio_pool.py` /
 * `app/schemas/external_tool.py` 保持同源安全规则：
 * 1. 命令白名单：仅放行 `npx` / `uvx` / `python` / `python3` / `node` 及其点号版本化解释器（如 `python3.13`）。
 * 2. 参数直传数组：按换行或带引号空白分词，绝不经过 shell。
 * 3. 环境变量只存变量名，且严禁透传宿主平台核心数据库/密钥/存储敏感变量。
 */

export const ALLOWED_STDIO_COMMANDS = ['npx', 'uvx', 'python3', 'python', 'node'] as const

const FORBIDDEN_STDIO_ENV_KEYS = new Set([
  'DATABASE_URL',
  'REDIS_URL',
  'CELERY_BROKER_URL',
  'CELERY_RESULT_BACKEND',
  'JWT_SECRET',
  'MCP_CREDENTIAL_KEY',
  'MINIO_ACCESS_KEY',
  'MINIO_SECRET_KEY',
  'INVITE_CODE',
  'LLM_API_KEY',
  'SENTRY_DSN',
  'METRICS_TOKEN',
])

const ENV_KEY_PATTERN = /^[A-Za-z_][A-Za-z0-9_]*$/

function commandBasename(command: string): string {
  const normalized = command.trim().replace(/\\/g, '/')
  const segments = normalized.split('/').filter(Boolean)
  return segments.length > 0 ? segments[segments.length - 1] : ''
}

export function isAllowedStdioCommand(command: string): boolean {
  const base = commandBasename(command)
  if (!base) return false
  if ((ALLOWED_STDIO_COMMANDS as readonly string[]).includes(base)) return true
  return ALLOWED_STDIO_COMMANDS.some((allowed) => base.startsWith(`${allowed}.`))
}

export function validateStdioCommand(command: string): string | null {
  const trimmed = command.trim()
  if (!trimmed) return '请填写 stdio 启动命令'
  if (!isAllowedStdioCommand(trimmed)) {
    return `命令不在白名单内（允许：${ALLOWED_STDIO_COMMANDS.join(', ')}）`
  }
  return null
}

/**
 * 将表单输入解析为启动参数数组：
 * - 含换行时按每行一个非空参数解析（适合含空格的文件路径）；
 * - 单行时支持常规空白分词与单/双引号包裹。
 */
export function parseStdioArgs(raw: string): string[] {
  const trimmed = raw.trim()
  if (!trimmed) return []
  if (trimmed.includes('\n')) {
    return trimmed
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
  }
  const tokens: string[] = []
  let current = ''
  let quote: '"' | "'" | null = null
  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i]
    if (quote) {
      if (ch === quote) {
        quote = null
      } else {
        current += ch
      }
    } else if (ch === '"' || ch === "'") {
      quote = ch
    } else if (/\s/.test(ch)) {
      if (current) {
        tokens.push(current)
        current = ''
      }
    } else {
      current += ch
    }
  }
  if (current) tokens.push(current)
  return tokens
}

export function parseEnvKeys(raw: string): string[] {
  if (!raw.trim()) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const part of raw.split(/[\s,;]+/)) {
    const key = part.trim()
    if (!key || seen.has(key)) continue
    seen.add(key)
    result.push(key)
  }
  return result
}

export function isForbiddenStdioEnvKey(key: string): boolean {
  const upper = key.trim().toUpperCase()
  return (
    FORBIDDEN_STDIO_ENV_KEYS.has(upper) ||
    upper.startsWith('POSTGRES_') ||
    upper.startsWith('MINIO_ROOT_')
  )
}

export function validateEnvKeys(keys: string[]): string | null {
  if (keys.length > 16) {
    return '单台服务器最多声明 16 个透传环境变量名'
  }
  for (const key of keys) {
    if (key.includes('=')) {
      return `仅填写环境变量名称（无需填值）：${key}`
    }
    if (!ENV_KEY_PATTERN.test(key)) {
      return `环境变量名格式不合法：${key}`
    }
    if (isForbiddenStdioEnvKey(key)) {
      return `禁止透传平台敏感环境变量: ${key}`
    }
  }
  return null
}
