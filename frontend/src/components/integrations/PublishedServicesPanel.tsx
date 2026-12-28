import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  createExternalA2AAgent,
  createPublishedEndpoint,
  deleteExternalA2AAgent,
  deletePublishedEndpoint,
  discoverExternalA2AAgent,
  fetchExternalA2AAgents,
  fetchPublishedEndpoints,
  updatePublishedEndpoint,
  type PublishedEndpointItem,
} from '../../api/integrations'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { CardSkeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'

interface TargetOption {
  id: string
  name: string
}

export function PublishedServicesPanel({
  agents,
  groups,
  projects,
}: {
  agents: TargetOption[]
  groups: TargetOption[]
  projects: TargetOption[]
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const [error, setError] = useState<string | null>(null)
  const [openPublish, setOpenPublish] = useState(false)
  const [openExternal, setOpenExternal] = useState(false)

  // 发布表单
  const [slug, setSlug] = useState('')
  const [pubName, setPubName] = useState('')
  const [pubDesc, setPubDesc] = useState('')
  const [targetType, setTargetType] = useState<'agent' | 'group'>('agent')
  const [targetId, setTargetId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [enableOpenai, setEnableOpenai] = useState(true)
  const [enableA2a, setEnableA2a] = useState(true)
  const [requireAuth, setRequireAuth] = useState(true)

  // 外部 A2A 表单
  const [extName, setExtName] = useState('')
  const [extUrl, setExtUrl] = useState('')
  const [extDesc, setExtDesc] = useState('')
  const [extAuthType, setExtAuthType] = useState<'none' | 'bearer' | 'api_key'>('none')
  const [extAuthHeader, setExtAuthHeader] = useState('X-API-Key')
  const [extCredential, setExtCredential] = useState('')

  const { data: endpoints = [], isLoading: loadingEndpoints } = useQuery({
    queryKey: ['publishedEndpoints'],
    queryFn: fetchPublishedEndpoints,
  })
  const { data: externalAgents = [], isLoading: loadingExternal } = useQuery({
    queryKey: ['externalA2aAgents'],
    queryFn: fetchExternalA2AAgents,
  })

  const currentTargets = targetType === 'agent' ? agents : groups
  const effectiveTargetId = targetId || currentTargets[0]?.id || ''

  const publishMut = useMutation({
    mutationFn: () =>
      createPublishedEndpoint({
        slug: slug.trim(),
        name: pubName.trim(),
        description: pubDesc.trim() || null,
        target_type: targetType,
        target_id: effectiveTargetId,
        project_id: projectId || null,
        enable_openai: enableOpenai,
        enable_a2a: enableA2a,
        require_auth: requireAuth,
      }),
    onSuccess: () => {
      setOpenPublish(false)
      setSlug('')
      setPubName('')
      setPubDesc('')
      setError(null)
      void qc.invalidateQueries({ queryKey: ['publishedEndpoints'] })
      toast.success('已发布外部服务端点')
    },
    onError: (err) => setError(extractError(err)),
  })

  const togglePubMut = useMutation({
    mutationFn: (item: PublishedEndpointItem) =>
      updatePublishedEndpoint(item.id, { enabled: !item.enabled }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['publishedEndpoints'] })
    },
    onError: (err) => setError(extractError(err)),
  })

  const deletePubMut = useMutation({
    mutationFn: (id: string) => deletePublishedEndpoint(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['publishedEndpoints'] })
      toast.success('已下线发布端点')
    },
    onError: (err) => setError(extractError(err)),
  })

  const createExtMut = useMutation({
    mutationFn: () =>
      createExternalA2AAgent({
        name: extName.trim(),
        base_url: extUrl.trim(),
        description: extDesc.trim() || null,
        auth_type: extAuthType,
        auth_header: extAuthType === 'api_key' ? extAuthHeader.trim() || 'X-API-Key' : null,
        credential: extAuthType !== 'none' ? extCredential.trim() || null : null,
      }),
    onSuccess: () => {
      setOpenExternal(false)
      setExtName('')
      setExtUrl('')
      setExtDesc('')
      setExtCredential('')
      setError(null)
      void qc.invalidateQueries({ queryKey: ['externalA2aAgents'] })
      toast.success('已注册外部 A2A Agent，平台内 Agent 现在可通过 call_a2a_agent 工具调用它')
    },
    onError: (err) => setError(extractError(err)),
  })

  const discoverMut = useMutation({
    mutationFn: (id: string) => discoverExternalA2AAgent(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['externalA2aAgents'] })
      toast.success('已成功发现并刷新远端 Agent Card')
    },
    onError: (err) => setError(extractError(err)),
  })

  const deleteExtMut = useMutation({
    mutationFn: (id: string) => deleteExternalA2AAgent(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['externalA2aAgents'] })
      toast.success('已移除外部 A2A Agent')
    },
    onError: (err) => setError(extractError(err)),
  })

  const copy = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text)
      toast.success(`已复制${label}`)
    } catch {
      toast.error('复制失败')
    }
  }

  return (
    <div className="space-y-6">
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {/* 1. 对外发布服务（OpenAI 兼容 + A2A Server） */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-ink">
              对外发布服务（OpenAI 兼容 &amp; A2A Server）
            </h2>
            <p className="text-xs text-ink-muted">
              平台根发现卡：<code className="font-mono">/.well-known/agent.json</code> · OpenAI
              接口：<code className="font-mono">/api/v1/openai/v1/chat/completions</code>
            </p>
          </div>
          <Button variant="primary" size="sm" leftIcon="plus" onClick={() => setOpenPublish(true)}>
            发布 Agent / 组
          </Button>
        </div>

        {loadingEndpoints ? (
          <CardSkeleton lines={3} />
        ) : endpoints.length === 0 ? (
          <EmptyState
            icon="bot"
            title="尚未发布任何外部服务"
            description="把常用 Agent 或 Agent 组发布为标准 OpenAI / A2A 端点，供 IDE、外部应用或其他 Agent 调用。"
            action={
              <Button variant="primary" size="sm" onClick={() => setOpenPublish(true)}>
                立即发布
              </Button>
            }
          />
        ) : (
          <div className="space-y-3">
            {endpoints.map((ep) => {
              const cardUrl = `${window.location.origin}${ep.a2a_card_path}`
              const rpcUrl = `${window.location.origin}${ep.a2a_rpc_path}`
              return (
                <Card key={ep.id} className="p-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-ink">{ep.name}</span>
                        <Badge tone={ep.enabled ? 'emerald' : 'amber'}>
                          {ep.enabled ? '在线' : '已停用'}
                        </Badge>
                        {ep.enable_openai && (
                          <Badge tone="brand">OpenAI: {ep.openai_model_id}</Badge>
                        )}
                        {ep.enable_a2a && <Badge tone="brand">A2A</Badge>}
                        <Badge tone="slate">
                          {ep.require_auth ? '需 API Key' : '免鉴权'} · {ep.rate_limit_rpm} RPM
                        </Badge>
                      </div>
                      {ep.description && <p className="text-xs text-ink-muted">{ep.description}</p>}
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        {ep.enable_a2a && (
                          <>
                            <Button
                              variant="ghost"
                              size="xs"
                              onClick={() => void copy(cardUrl, 'Agent Card URL')}
                            >
                              复制 Agent Card
                            </Button>
                            <Button
                              variant="ghost"
                              size="xs"
                              onClick={() => void copy(rpcUrl, 'A2A RPC URL')}
                            >
                              复制 A2A RPC
                            </Button>
                          </>
                        )}
                        {ep.enable_openai && (
                          <Button
                            variant="ghost"
                            size="xs"
                            onClick={() =>
                              void copy(
                                `curl -X POST ${window.location.origin}/api/v1/openai/v1/chat/completions -H "Authorization: Bearer <API_KEY>" -H "Content-Type: application/json" -d '{"model":"${ep.openai_model_id}","messages":[{"role":"user","content":"你好"}]}'`,
                                'OpenAI cURL 示例'
                              )
                            }
                          >
                            复制 OpenAI cURL
                          </Button>
                        )}
                      </div>
                      <p className="text-xs text-ink-faint">
                        累计调用：{ep.call_count} 次
                        {ep.last_called_at
                          ? ` · 最近调用：${new Date(ep.last_called_at).toLocaleString()}`
                          : ''}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <Button variant="secondary" size="sm" onClick={() => togglePubMut.mutate(ep)}>
                        {ep.enabled ? '停用' : '启用'}
                      </Button>
                      <Button
                        variant="danger"
                        size="sm"
                        onClick={async () => {
                          const ok = await confirm({
                            title: '下线发布端点',
                            description: `确认下线「${ep.name}」(${ep.slug})？外部请求将立即返回 404。`,
                            confirmText: '确认下线',
                            tone: 'danger',
                          })
                          if (ok) deletePubMut.mutate(ep.id)
                        }}
                      >
                        删除
                      </Button>
                    </div>
                  </div>
                </Card>
              )
            })}
          </div>
        )}
      </section>

      {/* 2. 反向接入外部 A2A Agent */}
      <section className="space-y-3 border-t border-line pt-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-ink">外部 A2A Agent（反向委派调用）</h2>
            <p className="text-xs text-ink-muted">
              注册符合 A2A 协议的外部智能体后，平台内 Agent 执行时会自动挂载{' '}
              <code className="font-mono">call_a2a_agent</code> 工具参与跨平台协作。
            </p>
          </div>
          <Button
            variant="secondary"
            size="sm"
            leftIcon="plus"
            onClick={() => setOpenExternal(true)}
          >
            注册外部 A2A Agent
          </Button>
        </div>

        {loadingExternal ? (
          <CardSkeleton lines={2} />
        ) : externalAgents.length === 0 ? (
          <Card className="p-4 text-xs text-ink-muted">
            尚未注册外部 A2A Agent。注册并探测其{' '}
            <code className="font-mono">.well-known/agent.json</code> 后，即可由工作台 Agent
            自主委派任务。
          </Card>
        ) : (
          <div className="space-y-3">
            {externalAgents.map((a) => (
              <Card key={a.id} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-ink">{a.name}</span>
                      <Badge tone={a.enabled ? 'emerald' : 'amber'}>
                        {a.enabled ? '已启用' : '已停用'}
                      </Badge>
                      <Badge tone="slate">鉴权：{a.auth_type}</Badge>
                      {a.card_json && <Badge tone="brand">已发现 Agent Card</Badge>}
                    </div>
                    <p className="truncate font-mono text-xs text-ink-soft">{a.base_url}</p>
                    {a.description && <p className="text-xs text-ink-muted">{a.description}</p>}
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      loading={discoverMut.isPending}
                      onClick={() => discoverMut.mutate(a.id)}
                    >
                      探测卡片
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={async () => {
                        const ok = await confirm({
                          title: '移除外部 A2A Agent',
                          description: `确定移除「${a.name}」？`,
                          confirmText: '确认移除',
                          tone: 'danger',
                        })
                        if (ok) deleteExtMut.mutate(a.id)
                      }}
                    >
                      移除
                    </Button>
                  </div>
                </div>
              </Card>
            ))}
          </div>
        )}
      </section>

      <Modal
        open={openPublish}
        onClose={() => setOpenPublish(false)}
        title="发布 Agent / Agent 组为标准服务"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenPublish(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={publishMut.isPending}
              disabled={!slug.trim() || !pubName.trim() || !effectiveTargetId}
              onClick={() => publishMut.mutate()}
            >
              确认发布
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="发布标识 (slug)"
              required
              placeholder="例如：code-reviewer"
              hint="仅限小写字母、数字、- 和 _"
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
            />
            <Input
              label="服务显示名"
              required
              placeholder="例如：代码审查专家"
              value={pubName}
              onChange={(e) => setPubName(e.target.value)}
            />
          </div>
          <Input
            label="服务简介（写入 A2A Agent Card）"
            value={pubDesc}
            onChange={(e) => setPubDesc(e.target.value)}
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="发布对象类型"
              value={targetType}
              onChange={(e) => {
                setTargetType(e.target.value as 'agent' | 'group')
                setTargetId('')
              }}
            >
              <option value="agent">单个 Agent</option>
              <option value="group">Agent 组</option>
            </Select>
            <Select
              label="选择对象"
              value={effectiveTargetId}
              onChange={(e) => setTargetId(e.target.value)}
            >
              {currentTargets.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </Select>
          </div>
          <Select
            label="关联项目上下文（可选）"
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
          >
            <option value="">不绑定项目</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </Select>
          <div className="flex flex-wrap gap-4 pt-1 text-xs text-ink-soft">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={enableOpenai}
                onChange={(e) => setEnableOpenai(e.target.checked)}
              />
              开启 OpenAI 兼容接口
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={enableA2a}
                onChange={(e) => setEnableA2a(e.target.checked)}
              />
              开启 A2A Agent Card / RPC
            </label>
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={requireAuth}
                onChange={(e) => setRequireAuth(e.target.checked)}
              />
              要求 API Key 鉴权
            </label>
          </div>
        </div>
      </Modal>

      <Modal
        open={openExternal}
        onClose={() => setOpenExternal(false)}
        title="注册外部 A2A Agent"
        description="URL 会经过 SSRF 安全校验，认证凭证采用 Fernet 加密存储。"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenExternal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createExtMut.isPending}
              disabled={!extName.trim() || !extUrl.trim()}
              onClick={() => createExtMut.mutate()}
            >
              注册
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <Input
            label="名称（工具调用标识）"
            required
            placeholder="例如：finance-analyst-agent"
            value={extName}
            onChange={(e) => setExtName(e.target.value)}
          />
          <Input
            label="外部 A2A Base URL"
            required
            placeholder="https://agent.example.com/a2a/finance"
            value={extUrl}
            onChange={(e) => setExtUrl(e.target.value)}
          />
          <Input
            label="能力描述"
            placeholder="简述该外部智能体擅长的任务，帮助平台内 Agent 决定何时委派"
            value={extDesc}
            onChange={(e) => setExtDesc(e.target.value)}
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Select
              label="鉴权方式"
              value={extAuthType}
              onChange={(e) => setExtAuthType(e.target.value as 'none' | 'bearer' | 'api_key')}
            >
              <option value="none">无鉴权</option>
              <option value="bearer">Bearer Token</option>
              <option value="api_key">自定义 API Key 请求头</option>
            </Select>
            {extAuthType === 'api_key' && (
              <Input
                label="请求头名称"
                value={extAuthHeader}
                onChange={(e) => setExtAuthHeader(e.target.value)}
                placeholder="X-API-Key"
              />
            )}
            {extAuthType !== 'none' && (
              <Input
                label="认证密钥（加密保存）"
                type="password"
                value={extCredential}
                onChange={(e) => setExtCredential(e.target.value)}
              />
            )}
          </div>
        </div>
      </Modal>
    </div>
  )
}
