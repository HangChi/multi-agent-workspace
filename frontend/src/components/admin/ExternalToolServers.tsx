/**
 * Admin registration, validation & review controls for governed external MCP servers.
 *
 * 细节：
 * - 032 收口 024 前端遗留项：提供可视化注册弹层，支持 Streamable HTTP 与本地子进程（stdio）双传输切换、
 *   白名单命令快捷填充与前置校验、参数数组预览及敏感环境变量名拦截；
 * - 尚无已发现工具版本（如刚注册待探测、或首次握手/发现失败）的服务器独立展示状态行与安全错误摘要，
 *   并支持一键「重新探测」触发异步校验发现；
 * - 凭证轮换走 Modal + password Input；撤销类破坏性操作走 useConfirm 二次确认。
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { extractError } from '../../api/client'
import {
  approveExternalTool,
  createExternalServer,
  fetchExternalServers,
  pauseMarketplaceTool,
  rejectExternalTool,
  resumeMarketplaceTool,
  revokeExternalCredential,
  revokeMarketplaceTool,
  rotateExternalCredential,
  validateExternalServer,
} from '../../api/endpoints'
import type { CreateExternalServerPayload, ExternalServer } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { Modal } from '../ui/Modal'
import { Skeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'
import {
  ALLOWED_STDIO_COMMANDS,
  parseEnvKeys,
  parseStdioArgs,
  validateEnvKeys,
  validateStdioCommand,
} from './externalMcpUtils'

export function ExternalToolServers() {
  const queryClient = useQueryClient()
  const confirm = useConfirm()
  const toast = useToast()
  const [reason, setReason] = useState('Reviewed source and data handling')
  const [error, setError] = useState<string | null>(null)

  /** 注册 MCP 服务器弹层表单状态 */
  const [createOpen, setCreateOpen] = useState(false)
  const [transport, setTransport] = useState<'http' | 'stdio'>('http')
  const [serverName, setServerName] = useState('')
  const [maintainer, setMaintainer] = useState('')
  const [description, setDescription] = useState('')
  const [sourceUrl, setSourceUrl] = useState('')
  // HTTP 专属
  const [endpointUrl, setEndpointUrl] = useState('')
  const [authMode, setAuthMode] = useState<'none' | 'static_bearer' | 'static_api_key'>('none')
  const [credLabel, setCredLabel] = useState('default')
  const [credValue, setCredValue] = useState('')
  const [credHeader, setCredHeader] = useState('X-API-Key')
  // stdio 专属
  const [stdioCommand, setStdioCommand] = useState('npx')
  const [stdioArgsRaw, setStdioArgsRaw] = useState('')
  const [envKeysRaw, setEnvKeysRaw] = useState('')
  const [formError, setFormError] = useState<string | null>(null)

  /** 轮换凭证弹层：目标服务器 + 旧凭证信息 */
  const [rotating, setRotating] = useState<{
    serverId: string
    label: string
    kind: 'bearer' | 'api_key'
  } | null>(null)
  const [rotateValue, setRotateValue] = useState('')

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['external-tool-servers'],
    queryFn: fetchExternalServers,
  })

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['external-tool-servers'] })
    void queryClient.invalidateQueries({ queryKey: ['marketplace-tools'] })
  }

  const resetCreateForm = () => {
    setTransport('http')
    setServerName('')
    setMaintainer('')
    setDescription('')
    setSourceUrl('')
    setEndpointUrl('')
    setAuthMode('none')
    setCredLabel('default')
    setCredValue('')
    setCredHeader('X-API-Key')
    setStdioCommand('npx')
    setStdioArgsRaw('')
    setEnvKeysRaw('')
    setFormError(null)
  }

  const createMutation = useMutation({
    mutationFn: (payload: CreateExternalServerPayload) => createExternalServer(payload),
    onSuccess: (created) => {
      setCreateOpen(false)
      resetCreateForm()
      toast.success('MCP 服务器已注册', `已自动入队探测「${created.name}」的工具列表`)
      invalidate()
    },
    onError: (cause) => setFormError(extractError(cause)),
  })

  const validateMutation = useMutation({
    mutationFn: (serverId: string) => validateExternalServer(serverId),
    onSuccess: () => {
      toast.info('已触发重新探测', '后台正在握手并拉取最新工具定义')
      invalidate()
    },
    onError: (cause) => setError(extractError(cause)),
  })

  const review = useMutation({
    mutationFn: ({
      serverId,
      versionId,
      approve,
    }: {
      serverId: string
      versionId: string
      approve: boolean
    }) =>
      approve
        ? approveExternalTool(serverId, versionId, { reason })
        : rejectExternalTool(serverId, versionId, { reason }),
    onSuccess: invalidate,
    onError: (cause) => setError(extractError(cause)),
  })
  const lifecycle = useMutation({
    mutationFn: ({
      listingId,
      action,
    }: {
      listingId: string
      action: 'pause' | 'resume' | 'revoke'
    }) => {
      if (action === 'pause') return pauseMarketplaceTool(listingId, { reason })
      if (action === 'resume') return resumeMarketplaceTool(listingId, { reason })
      return revokeMarketplaceTool(listingId, { reason })
    },
    onSuccess: invalidate,
    onError: (cause) => setError(extractError(cause)),
  })
  const credentialMutation = useMutation({
    mutationFn: ({ serverId, credentialId }: { serverId: string; credentialId: string }) =>
      revokeExternalCredential(serverId, credentialId),
    onSuccess: invalidate,
    onError: (cause) => setError(extractError(cause)),
  })
  const rotateMutation = useMutation({
    mutationFn: ({
      serverId,
      label,
      kind,
      value,
    }: {
      serverId: string
      label: string
      kind: 'bearer' | 'api_key'
      value: string
    }) => rotateExternalCredential(serverId, { label, kind, value }),
    onSuccess: () => {
      setRotating(null)
      setRotateValue('')
      toast.success('凭证已轮换', '旧凭证已失效，新凭证不会回显')
      invalidate()
    },
    onError: (cause) => setError(extractError(cause)),
  })

  const revokeCredential = async (serverId: string, credentialId: string, label: string) => {
    const ok = await confirm({
      title: `撤销凭证「${label}」？`,
      description: '撤销后使用该凭证的工具调用会立即失败，需要轮换新凭证才能恢复。',
      confirmText: '撤销',
      tone: 'danger',
    })
    if (ok) credentialMutation.mutate({ serverId, credentialId })
  }

  const revokeListing = async (listingId: string, name: string) => {
    const ok = await confirm({
      title: `撤销发布「${name}」？`,
      description: '撤销后该工具从市场下架，已安装的用户会失去访问。',
      confirmText: '撤销发布',
      tone: 'danger',
    })
    if (ok) lifecycle.mutate({ listingId, action: 'revoke' })
  }

  const parsedArgs = transport === 'stdio' ? parseStdioArgs(stdioArgsRaw) : []
  const parsedEnvKeys = parseEnvKeys(envKeysRaw)
  const stdioCmdError = transport === 'stdio' ? validateStdioCommand(stdioCommand) : null
  const envKeysError = parsedEnvKeys.length > 0 ? validateEnvKeys(parsedEnvKeys) : null

  const canSubmitCreate = (() => {
    if (!serverName.trim() || !maintainer.trim() || !description.trim()) return false
    if (envKeysError) return false
    if (transport === 'stdio') {
      return !stdioCmdError && parsedArgs.length <= 32
    }
    if (!endpointUrl.trim()) return false
    if (authMode !== 'none' && (!credLabel.trim() || !credValue.trim())) return false
    return true
  })()

  const handleCreateSubmit = () => {
    setFormError(null)
    if (!canSubmitCreate) return

    if (transport === 'stdio') {
      const payload: CreateExternalServerPayload = {
        name: serverName.trim(),
        description: description.trim(),
        maintainer: maintainer.trim(),
        transport: 'stdio',
        command: stdioCommand.trim(),
        args: parsedArgs,
        env_keys: parsedEnvKeys,
        auth_mode: 'none',
      }
      if (sourceUrl.trim()) payload.source_url = sourceUrl.trim()
      createMutation.mutate(payload)
      return
    }

    const payload: CreateExternalServerPayload = {
      name: serverName.trim(),
      description: description.trim(),
      maintainer: maintainer.trim(),
      transport: 'http',
      endpoint_url: endpointUrl.trim(),
      auth_mode: authMode,
    }
    if (sourceUrl.trim()) payload.source_url = sourceUrl.trim()
    if (parsedEnvKeys.length > 0) payload.env_keys = parsedEnvKeys
    if (authMode !== 'none') {
      payload.credential = {
        label: credLabel.trim(),
        kind: authMode === 'static_bearer' ? 'bearer' : 'api_key',
        value: credValue.trim(),
        ...(authMode === 'static_api_key' && credHeader.trim()
          ? { header_name: credHeader.trim() }
          : {}),
      }
    }
    createMutation.mutate(payload)
  }

  const renderServerCredentials = (server: ExternalServer) =>
    server.credentials?.map((credential) => (
      <div key={credential.id} className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
        <span>
          {credential.label} · {credential.status}
        </span>
        {credential.status === 'active' && (
          <>
            <Button
              size="sm"
              variant="ghost"
              tone="danger"
              disabled={credentialMutation.isPending}
              onClick={() => void revokeCredential(server.id, credential.id, credential.label)}
            >
              撤销凭证
            </Button>
            <Button
              size="sm"
              variant="secondary"
              disabled={rotateMutation.isPending}
              onClick={() => {
                setRotating({
                  serverId: server.id,
                  label: `${credential.label}-rotated`,
                  kind: credential.kind as 'bearer' | 'api_key',
                })
                setRotateValue('')
              }}
            >
              轮换凭证
            </Button>
          </>
        )}
      </div>
    ))

  if (isLoading)
    return (
      <Card>
        <div className="space-y-3" aria-hidden="true">
          <Skeleton className="h-4 w-32" />
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </div>
      </Card>
    )

  const servers = data?.items ?? []

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">外部工具审核</h2>
          <p className="mt-1 text-xs text-ink-muted">
            支持注册远程 HTTP 或本地子进程（stdio）MCP
            服务器；仅发布验证通过的工具版本，凭证值不会显示。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge tone="slate">{data?.total ?? 0} 个服务器</Badge>
          <Button
            size="sm"
            variant="primary"
            onClick={() => {
              resetCreateForm()
              setCreateOpen(true)
            }}
          >
            注册服务器
          </Button>
        </div>
      </div>
      {isError && <ErrorBanner error="外部工具服务器加载失败" retry={() => void refetch()} />}
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mt-3" />}
      <div className="mt-4 max-w-md">
        <Input
          label="审核说明"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          hint="发布 / 拒绝 / 暂停等操作会带上这条说明进入审计日志"
          maxLength={200}
        />
      </div>

      {!isError && servers.length === 0 ? (
        <EmptyState
          className="mt-4"
          icon="plug"
          title="还没有发现外部工具服务器"
          description="点击「注册服务器」接入远程 HTTP 或本地 stdio MCP 服务，探测通过后即可发布到工具市场。"
          action={
            <Button
              size="sm"
              variant="primary"
              onClick={() => {
                resetCreateForm()
                setCreateOpen(true)
              }}
            >
              注册服务器
            </Button>
          }
        />
      ) : (
        <div className="mt-4 divide-y divide-line-subtle">
          {servers.flatMap((server) => {
            if (server.tools.length === 0) {
              return [
                <div key={server.id} className="flex flex-wrap items-center gap-3 py-3">
                  <div className="min-w-0 flex-1">
                    <p className="flex flex-wrap items-center gap-2 truncate text-sm font-medium text-ink">
                      <span>{server.name}</span>
                      <Badge tone={server.transport === 'stdio' ? 'sky' : 'slate'}>
                        {server.transport === 'stdio' ? 'stdio' : 'HTTP'}
                      </Badge>
                    </p>
                    <p className="mt-0.5 truncate text-xs text-ink-muted">
                      {server.transport === 'stdio' && server.command
                        ? `${server.command} ${(server.args ?? []).join(' ')}`.trim()
                        : server.endpoint_url}
                      {server.env_keys && server.env_keys.length > 0
                        ? ` · 环境变量：${server.env_keys.join(', ')}`
                        : ''}
                      {' · 尚未发现已就绪工具版本'}
                    </p>
                    {server.last_validation?.safe_error && (
                      <p className="mt-1 text-xs text-rose-600 dark:text-rose-400">
                        {server.last_validation.safe_error}
                      </p>
                    )}
                  </div>
                  <Badge
                    tone={
                      server.current_validation_status === 'passed'
                        ? 'emerald'
                        : server.current_validation_status === 'failed'
                          ? 'rose'
                          : 'amber'
                    }
                  >
                    {server.current_validation_status ?? '待验证'}
                  </Badge>
                  {renderServerCredentials(server)}
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={validateMutation.isPending}
                    onClick={() => validateMutation.mutate(server.id)}
                  >
                    重新探测
                  </Button>
                </div>,
              ]
            }

            return server.tools.map((tool, index) => (
              <div key={tool.id} className="flex flex-wrap items-center gap-3 py-3">
                <div className="min-w-0 flex-1">
                  <p className="flex flex-wrap items-center gap-2 truncate text-sm font-medium text-ink">
                    {server.name} / {tool.external_name}
                    {/* 024：传输形态一眼可见——stdio 的排查路径与 HTTP 完全不同 */}
                    <Badge tone={server.transport === 'stdio' ? 'sky' : 'slate'}>
                      {server.transport === 'stdio' ? 'stdio' : 'HTTP'}
                    </Badge>
                  </p>
                  <p className="truncate text-xs text-ink-muted">
                    {server.transport === 'stdio' && server.command
                      ? `${server.command} ${(server.args ?? []).join(' ')} · `
                      : ''}
                    v{tool.version} · {tool.description}
                  </p>
                </div>
                <Badge tone={server.current_validation_status === 'passed' ? 'emerald' : 'amber'}>
                  {server.current_validation_status ?? '待验证'}
                </Badge>
                {index === 0 && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={validateMutation.isPending}
                    onClick={() => validateMutation.mutate(server.id)}
                  >
                    重新探测
                  </Button>
                )}
                {renderServerCredentials(server)}
                <div className="flex flex-wrap gap-2">
                  {tool.listing_status === 'published' && tool.listing_id ? (
                    <>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={lifecycle.isPending}
                        onClick={() =>
                          lifecycle.mutate({ listingId: tool.listing_id!, action: 'pause' })
                        }
                      >
                        暂停
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        tone="danger"
                        disabled={lifecycle.isPending}
                        onClick={() => void revokeListing(tool.listing_id!, tool.external_name)}
                      >
                        撤销
                      </Button>
                    </>
                  ) : tool.listing_status === 'paused' && tool.listing_id ? (
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={lifecycle.isPending}
                      onClick={() =>
                        lifecycle.mutate({ listingId: tool.listing_id!, action: 'resume' })
                      }
                    >
                      恢复
                    </Button>
                  ) : (
                    <>
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={review.isPending || server.current_validation_status !== 'passed'}
                        onClick={() =>
                          review.mutate({ serverId: server.id, versionId: tool.id, approve: true })
                        }
                      >
                        发布
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={review.isPending}
                        onClick={() =>
                          review.mutate({ serverId: server.id, versionId: tool.id, approve: false })
                        }
                      >
                        拒绝
                      </Button>
                    </>
                  )}
                </div>
              </div>
            ))
          })}
        </div>
      )}

      {/* 注册 MCP 工具服务器弹层：支持 Streamable HTTP 与本地子进程 (stdio) */}
      <Modal
        open={createOpen}
        onClose={() => {
          setCreateOpen(false)
          setFormError(null)
        }}
        title="注册外部 MCP 服务器"
        description="提交后自动触发连接握手与工具发现；审核通过的工具版本才会在工具市场上架。"
        size="lg"
        icon={
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-50 text-brand-600 ring-1 ring-inset ring-brand-100">
            <Icon name="plug" className="h-4 w-4" />
          </span>
        }
        footer={
          <>
            <Button
              variant="secondary"
              onClick={() => {
                setCreateOpen(false)
                setFormError(null)
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              loading={createMutation.isPending}
              disabled={!canSubmitCreate}
              onClick={handleCreateSubmit}
            >
              提交注册并探测
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          {formError && <ErrorBanner error={formError} onDismiss={() => setFormError(null)} />}

          <div>
            <p className="mb-1.5 text-ui font-medium text-ink-soft">传输协议</p>
            <div className="grid grid-cols-2 gap-2 rounded-xl bg-surface-muted p-1">
              <button
                type="button"
                onClick={() => setTransport('http')}
                className={`rounded-lg px-3 py-2 text-left text-xs font-medium transition ${
                  transport === 'http'
                    ? 'bg-surface text-ink shadow-xs ring-1 ring-line'
                    : 'text-ink-muted hover:text-ink'
                }`}
              >
                <div className="font-semibold">远程服务 (HTTP)</div>
                <div className="mt-0.5 text-[11px] text-ink-muted">
                  连接已部署的 Streamable HTTP 端点
                </div>
              </button>
              <button
                type="button"
                onClick={() => setTransport('stdio')}
                className={`rounded-lg px-3 py-2 text-left text-xs font-medium transition ${
                  transport === 'stdio'
                    ? 'bg-surface text-ink shadow-xs ring-1 ring-line'
                    : 'text-ink-muted hover:text-ink'
                }`}
              >
                <div className="font-semibold">本地子进程 (stdio)</div>
                <div className="mt-0.5 text-[11px] text-ink-muted">
                  在 Worker 常驻池启动 npx / uvx / python 子进程
                </div>
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="服务器名称"
              value={serverName}
              onChange={(e) => setServerName(e.target.value)}
              placeholder="如 Memory MCP / GitHub MCP"
              maxLength={100}
              required
            />
            <Input
              label="维护者"
              value={maintainer}
              onChange={(e) => setMaintainer(e.target.value)}
              placeholder="如 平台工程组"
              maxLength={100}
              required
            />
          </div>

          <Textarea
            label="服务说明"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="说明该 MCP 服务器提供的核心工具与数据访问边界"
            rows={2}
            maxLength={4000}
            required
          />

          {transport === 'http' ? (
            <>
              <Input
                label="端点地址"
                value={endpointUrl}
                onChange={(e) => setEndpointUrl(e.target.value)}
                placeholder="https://mcp.example.com/mcp"
                hint="受 SSRF 安全策略保护，禁止指向内网回环与云元数据地址"
                required
              />

              <Select
                label="认证方式"
                value={authMode}
                onChange={(e) =>
                  setAuthMode(e.target.value as 'none' | 'static_bearer' | 'static_api_key')
                }
              >
                <option value="none">无认证（匿名访问）</option>
                <option value="static_bearer">静态 Bearer 凭证</option>
                <option value="static_api_key">静态自定义请求头凭证</option>
              </Select>

              {authMode !== 'none' && (
                <div className="space-y-3 rounded-xl border border-line bg-surface-muted/50 p-3">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Input
                      label="凭证标签"
                      value={credLabel}
                      onChange={(e) => setCredLabel(e.target.value)}
                      placeholder="如 production"
                      required
                    />
                    {authMode === 'static_api_key' && (
                      <Input
                        label="请求头名称"
                        value={credHeader}
                        onChange={(e) => setCredHeader(e.target.value)}
                        placeholder="X-API-Key"
                      />
                    )}
                  </div>
                  <Input
                    label="初始凭证值"
                    type="password"
                    value={credValue}
                    onChange={(e) => setCredValue(e.target.value)}
                    autoComplete="new-password"
                    placeholder="加密存储，提交后永不回显"
                    required
                  />
                </div>
              )}
            </>
          ) : (
            <div className="space-y-3 rounded-xl border border-line bg-surface-muted/40 p-3.5">
              <div>
                <Input
                  label="启动命令"
                  value={stdioCommand}
                  onChange={(e) => setStdioCommand(e.target.value)}
                  error={stdioCmdError}
                  hint="不经过 shell 直接 exec；仅放行平台白名单解释器/包启动器"
                  placeholder="npx"
                  required
                />
                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-ink-muted">快捷选择：</span>
                  {ALLOWED_STDIO_COMMANDS.map((cmd) => (
                    <button
                      key={cmd}
                      type="button"
                      onClick={() => setStdioCommand(cmd)}
                      className={`rounded-md px-2 py-0.5 font-mono text-xs transition ${
                        stdioCommand.trim() === cmd
                          ? 'bg-brand-600 text-white'
                          : 'bg-surface text-ink-soft ring-1 ring-line hover:bg-surface-muted'
                      }`}
                    >
                      {cmd}
                    </button>
                  ))}
                </div>
              </div>

              <Textarea
                label="启动参数"
                value={stdioArgsRaw}
                onChange={(e) => setStdioArgsRaw(e.target.value)}
                rows={3}
                placeholder={
                  '每行一个参数，或单行空格分隔，例如：\n-y\n@modelcontextprotocol/server-memory'
                }
                hint={
                  parsedArgs.length > 0
                    ? `实传 argv（共 ${parsedArgs.length} 项）：${JSON.stringify(parsedArgs)}`
                    : '留空表示不附带额外命令行参数（上限 32 项）'
                }
                error={parsedArgs.length > 32 ? '启动参数最多 32 项' : null}
              />

              <Input
                label="透传环境变量名"
                value={envKeysRaw}
                onChange={(e) => setEnvKeysRaw(e.target.value)}
                placeholder="如 GITHUB_PERSONAL_TOKEN, BRAVE_API_KEY（仅填变量名，逗号分隔）"
                error={envKeysError}
                hint="仅声明允许从 Worker 运行环境按名注入的变量名（值不落库）；平台核心数据库与主密钥变量一律禁止透传"
              />
            </div>
          )}

          <Input
            label="源码或文档地址（可选）"
            value={sourceUrl}
            onChange={(e) => setSourceUrl(e.target.value)}
            placeholder="https://github.com/modelcontextprotocol/servers"
          />
        </div>
      </Modal>

      {/* 轮换凭证：password 输入 + 不自动填充 + 提交后清空。 */}
      <Modal
        open={!!rotating}
        onClose={() => {
          setRotating(null)
          setRotateValue('')
        }}
        title="轮换凭证"
        description="提交后立即生效，旧凭证同时失效。凭证值不会回显，也不会写入审计日志。"
        icon={
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-50 text-brand-600 ring-1 ring-inset ring-brand-100">
            <Icon name="key" className="h-4 w-4" />
          </span>
        }
        footer={
          <>
            <Button
              variant="secondary"
              onClick={() => {
                setRotating(null)
                setRotateValue('')
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              loading={rotateMutation.isPending}
              disabled={!rotateValue.trim()}
              onClick={() => {
                if (!rotating || !rotateValue.trim()) return
                rotateMutation.mutate({
                  serverId: rotating.serverId,
                  label: rotating.label,
                  kind: rotating.kind,
                  value: rotateValue.trim(),
                })
              }}
            >
              确认轮换
            </Button>
          </>
        }
      >
        <Input
          label="新凭证值"
          type="password"
          value={rotateValue}
          onChange={(e) => setRotateValue(e.target.value)}
          autoComplete="new-password"
          placeholder="仅本次提交，不会保存到浏览器"
          required
        />
      </Modal>
    </Card>
  )
}
