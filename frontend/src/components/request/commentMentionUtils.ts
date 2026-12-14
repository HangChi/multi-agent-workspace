/**
 * 评论 `@提及` 清洗辅助（F-04）：
 * 用户从浮层点选 `@bob@company.com` 后若在输入框内删掉了对应文字，提交时自动剔除幽灵提及 ID。
 */

const MENTION_TOKEN_RE =
  /(?<![A-Za-z0-9._%+-])@([A-Za-z0-9._%+-]+(?:@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?)/g

export function extractActiveMentionTokens(body: string): Set<string> {
  const tokens = new Set<string>()
  for (const match of body.matchAll(MENTION_TOKEN_RE)) {
    const cleaned = match[1]
      .replace(/[.,;:!?)\]}]+$/, '')
      .trim()
      .toLowerCase()
    if (cleaned) tokens.add(cleaned)
  }
  return tokens
}

export function filterActiveMentionedIds(
  body: string,
  selectedIds: readonly string[],
  colleagues: readonly { id: string; email: string }[]
): string[] {
  if (selectedIds.length === 0) return []
  const tokens = extractActiveMentionTokens(body)
  if (tokens.size === 0) return []

  const byId = new Map(colleagues.map((u) => [u.id, u.email.trim().toLowerCase()]))
  return selectedIds.filter((uid) => {
    const email = byId.get(uid)
    if (!email) return false
    const local = email.split('@')[0]
    return tokens.has(email) || (Boolean(local) && tokens.has(local))
  })
}
