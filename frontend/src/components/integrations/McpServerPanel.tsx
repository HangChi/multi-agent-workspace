/**
 * 工作台反向 MCP Server 接入指引面板（052）：
 * 展示 Streamable HTTP MCP 端点、内置工作台工具清单与一键复制 IDE 客户端配置。
 */

import { useQuery } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import { fetchWorkbenchMcpManifest } from '../../api/integrations'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { CardSkeleton } from '../ui/Skeleton'
import { useToast } from '../ui/useToast'

export function McpServerPanel() {
  const toast = useToast()
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ['workbenchMcpManifest'],
    queryFn: fetchWorkbenchMcpManifest,
  })

  const copyText = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value)
      toast.success(`已复制${label}`)
    } catch {
      toast.error('复制失败，请手动选中复制')
    }
  }

  if (isLoading) return <CardSkeleton lines={4} />
  if (error) return <ErrorBanner error={extractError(error)} retry={() => void refetch()} />
  if (!data) return null

  const configText = JSON.stringify(data.client_config, null, 2)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-ink">
            工作台 MCP Server（供 IDE / 外部客户端调用）
          </h2>
          <p className="text-xs text-ink-muted">
            在 Cursor、Claude Desktop 或任意支持 Streamable HTTP MCP 的客户端中使用工作台开放 API
            Key 接入，直接建单、派发 Agent、查 Diff 与检索知识库。
          </p>
        </div>
        <Badge tone="brand">MCP {data.protocol_version}</Badge>
      </div>

      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 space-y-1">
            <p className="text-xs font-medium text-ink">远程 MCP 端点地址</p>
            <code className="block truncate rounded bg-surface-subtle px-2.5 py-1 font-mono text-xs text-ink">
              POST {data.endpoint_url}
            </code>
          </div>
          <Button
            size="sm"
            variant="secondary"
            leftIcon="copy"
            onClick={() => void copyText(data.endpoint_url, 'MCP 端点地址')}
          >
            复制端点
          </Button>
        </div>

        <div className="space-y-1.5 border-t border-line-subtle pt-3">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-medium text-ink">客户端配置模板（替换 API Key 即可使用）</p>
            <Button
              size="xs"
              variant="primary"
              leftIcon="copy"
              onClick={() => void copyText(configText, 'MCP 客户端配置')}
            >
              一键复制 JSON 配置
            </Button>
          </div>
          <pre className="max-h-56 overflow-auto rounded-lg border border-[#262932] bg-[#111318] p-3 font-mono text-xs leading-relaxed text-[#EAECF1]">
            <code>{configText}</code>
          </pre>
        </div>
      </Card>

      <Card className="p-4">
        <h3 className="mb-3 text-sm font-semibold text-ink">
          已暴露的工作台工具 ({data.tools.length})
        </h3>
        <ul className="divide-y divide-line-subtle">
          {data.tools.map((tool) => (
            <li key={tool.name} className="flex flex-wrap items-start justify-between gap-2 py-2.5">
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex flex-wrap items-center gap-2">
                  <code className="font-mono text-xs font-semibold text-ink">{tool.name}</code>
                  <Badge tone={tool.write ? 'amber' : 'emerald'}>
                    {tool.write ? '写操作 · 审计' : '只读'}
                  </Badge>
                  <Badge tone="slate">scope: {tool.required_scope}</Badge>
                </div>
                <p className="text-xs text-ink-muted">{tool.description}</p>
              </div>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
