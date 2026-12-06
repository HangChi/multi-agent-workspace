/**
 * 轻量级安全排版渲染器：把 Agent 流式输出与最终 Markdown 文本渲染为高可读排版，
 * 不使用 dangerouslySetInnerHTML，天然杜绝 XSS，支持流式未闭合代码块平滑展示与打字光标。
 */

import { Fragment, memo, useMemo, type ReactNode } from 'react'

import { cn } from '../ui/cn'

interface FormattedOutputProps {
  content: string
  /** 是否正在流式生成（末尾显示呼吸光标） */
  streaming?: boolean
  className?: string
}

/** 行内语法解析：**加粗**、`行内代码`、[链接文本](https://...) */
function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  const pattern = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g
  let lastIndex = 0
  let match: RegExpExecArray | null
  let key = 0

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index))
    }
    const token = match[0]
    if (token.startsWith('**') && token.endsWith('**')) {
      nodes.push(
        <strong key={`b-${key++}`} className="font-semibold text-ink">
          {token.slice(2, -2)}
        </strong>
      )
    } else if (token.startsWith('`') && token.endsWith('`')) {
      nodes.push(
        <code
          key={`c-${key++}`}
          className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[12.5px] text-accent ring-1 ring-inset ring-line-subtle"
        >
          {token.slice(1, -1)}
        </code>
      )
    } else if (token.startsWith('[')) {
      const closeBracket = token.indexOf('](')
      const label = token.slice(1, closeBracket)
      const href = token.slice(closeBracket + 2, -1)
      nodes.push(
        <a
          key={`a-${key++}`}
          href={href}
          target="_blank"
          rel="noreferrer noopener"
          className="font-medium text-accent underline decoration-accent/40 underline-offset-2 hover:decoration-accent"
        >
          {label}
        </a>
      )
    }
    lastIndex = pattern.lastIndex
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex))
  }
  return nodes
}

type Block =
  | { type: 'code'; lang: string; code: string }
  | { type: 'heading'; level: 1 | 2 | 3 | 4; text: string }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: string[] }
  | { type: 'quote'; lines: string[] }
  | { type: 'table'; headers: string[]; rows: string[][] }
  | { type: 'hr' }
  | { type: 'paragraph'; text: string }

function splitTableCells(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '')
  return trimmed.split('|').map((c) => c.trim())
}

function parseBlocks(source: string): Block[] {
  const normalized = source.replace(/\r\n/g, '\n')
  const lines = normalized.split('\n')
  const blocks: Block[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()

    if (!trimmed) {
      i += 1
      continue
    }

    // 围栏代码块（兼容流式尚未闭合的末尾代码块）
    if (trimmed.startsWith('```')) {
      const lang = trimmed.slice(3).trim()
      const codeLines: string[] = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i])
        i += 1
      }
      if (i < lines.length && lines[i].trim().startsWith('```')) {
        i += 1
      }
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') })
      continue
    }

    // 分割线
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push({ type: 'hr' })
      i += 1
      continue
    }

    // 标题
    const headingMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed)
    if (headingMatch) {
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length as 1 | 2 | 3 | 4,
        text: headingMatch[2],
      })
      i += 1
      continue
    }

    // GFM 表格
    if (
      trimmed.includes('|') &&
      i + 1 < lines.length &&
      /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(lines[i + 1])
    ) {
      const headers = splitTableCells(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim() !== '') {
        rows.push(splitTableCells(lines[i]))
        i += 1
      }
      blocks.push({ type: 'table', headers, rows })
      continue
    }

    // 引用块
    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = []
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''))
        i += 1
      }
      blocks.push({ type: 'quote', lines: quoteLines })
      continue
    }

    // 无序列表
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*+]\s+/, ''))
        i += 1
      }
      blocks.push({ type: 'ul', items })
      continue
    }

    // 有序列表
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ''))
        i += 1
      }
      blocks.push({ type: 'ol', items })
      continue
    }

    // 普通段落（连续非特殊行合并，保留行内软换行）
    const paraLines: string[] = [line]
    i += 1
    while (i < lines.length) {
      const next = lines[i]
      const nextTrimmed = next.trim()
      if (
        !nextTrimmed ||
        nextTrimmed.startsWith('```') ||
        nextTrimmed.startsWith('#') ||
        nextTrimmed.startsWith('>') ||
        /^[-*+]\s+/.test(nextTrimmed) ||
        /^\d+\.\s+/.test(nextTrimmed) ||
        /^(-{3,}|\*{3,}|_{3,})$/.test(nextTrimmed)
      ) {
        break
      }
      paraLines.push(next)
      i += 1
    }
    blocks.push({ type: 'paragraph', text: paraLines.join('\n') })
  }

  return blocks
}

const CURSOR = (
  <span
    aria-hidden="true"
    className="ml-0.5 inline-block h-[1.05em] w-[7px] translate-y-[2px] rounded-[1.5px] bg-accent align-baseline animate-pulse"
  />
)

export const FormattedOutput = memo(function FormattedOutput({
  content,
  streaming = false,
  className,
}: FormattedOutputProps) {
  const blocks = useMemo(() => parseBlocks(content), [content])

  if (blocks.length === 0) {
    return streaming ? <div className={cn('py-1', className)}>{CURSOR}</div> : null
  }

  return (
    <div className={cn('space-y-3 text-[14px] leading-[1.7] text-ink', className)}>
      {blocks.map((block, idx) => {
        const isLast = idx === blocks.length - 1
        const tailCursor = streaming && isLast ? CURSOR : null

        switch (block.type) {
          case 'heading': {
            const cls =
              block.level === 1
                ? 'font-display text-lg font-semibold tracking-tight text-ink pt-1'
                : block.level === 2
                  ? 'font-display text-base font-semibold tracking-tight text-ink pt-1'
                  : 'text-sm font-semibold text-ink pt-0.5'
            return (
              <h3 key={idx} className={cls}>
                {renderInline(block.text)}
                {tailCursor}
              </h3>
            )
          }
          case 'code':
            return (
              <div
                key={idx}
                className="overflow-hidden rounded-lg border border-[#262932] bg-[#111318] text-[#EAECF1]"
              >
                {block.lang && (
                  <div className="flex items-center justify-between border-b border-white/[0.08] px-3 py-1 font-mono text-[11px] uppercase tracking-wider text-[#8C92A0]">
                    <span>{block.lang}</span>
                  </div>
                )}
                <pre className="overflow-x-auto px-3.5 py-3 font-mono text-xs leading-relaxed">
                  <code>{block.code}</code>
                  {tailCursor}
                </pre>
              </div>
            )
          case 'ul':
            return (
              <ul
                key={idx}
                className="list-disc space-y-1.5 pl-5 text-ink-soft marker:text-ink-faint"
              >
                {block.items.map((item, itemIdx) => (
                  <li key={itemIdx} className="leading-relaxed">
                    {renderInline(item)}
                    {isLast && itemIdx === block.items.length - 1 ? tailCursor : null}
                  </li>
                ))}
              </ul>
            )
          case 'ol':
            return (
              <ol
                key={idx}
                className="list-decimal space-y-1.5 pl-5 text-ink-soft marker:font-mono marker:text-xs marker:text-ink-faint"
              >
                {block.items.map((item, itemIdx) => (
                  <li key={itemIdx} className="leading-relaxed">
                    {renderInline(item)}
                    {isLast && itemIdx === block.items.length - 1 ? tailCursor : null}
                  </li>
                ))}
              </ol>
            )
          case 'quote':
            return (
              <blockquote
                key={idx}
                className="rounded-r-md border-l-2 border-accent/60 bg-surface-muted/70 px-3.5 py-2 text-[13.5px] text-ink-soft"
              >
                {block.lines.map((line, lIdx) => (
                  <Fragment key={lIdx}>
                    {lIdx > 0 && <br />}
                    {renderInline(line)}
                  </Fragment>
                ))}
                {tailCursor}
              </blockquote>
            )
          case 'table':
            return (
              <div key={idx} className="overflow-x-auto rounded-lg border border-line">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="border-b border-line bg-surface-muted/80 text-ink">
                    <tr>
                      {block.headers.map((header, hIdx) => (
                        <th key={hIdx} className="px-3 py-2 font-semibold">
                          {renderInline(header)}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line-subtle bg-surface text-ink-soft">
                    {block.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        {row.map((cell, cIdx) => (
                          <td key={cIdx} className="px-3 py-2 align-top">
                            {renderInline(cell)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
                {tailCursor}
              </div>
            )
          case 'hr':
            return <hr key={idx} className="border-line-subtle" />
          case 'paragraph': {
            const lines = block.text.split('\n')
            return (
              <p key={idx} className="whitespace-pre-wrap break-words text-ink-soft">
                {lines.map((line, lIdx) => (
                  <Fragment key={lIdx}>
                    {lIdx > 0 && '\n'}
                    {renderInline(line)}
                  </Fragment>
                ))}
                {tailCursor}
              </p>
            )
          }
        }
      })}
    </div>
  )
})
