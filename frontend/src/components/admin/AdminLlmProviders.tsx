/**
 * 管理端多模型供应商配置与连通性探针面板（034 #10）。
 *
 * - 支持注册/编辑/启停/设默认/删除 OpenAI 兼容模型供应商；
 * - API Key 以 Fernet 加密落库，界面仅展示脱敏末 4 位（如 `sk-****9f2a`）；
 * - 一键「连通性探针」实时检测网关可用性、延迟毫秒数与远端模型目录。
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { extractError } from '../../api/client'
import {
  createLlmProvider,
  deleteLlmProvider,
  fetchLlmProviders,
  probeLlmProvider,
  updateLlmProvider,
} from '../../api/endpoints'
import type { LlmProvider } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, NumberInput, Textarea } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { Modal } from '../ui/Modal'
import { Skeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'

function parseModelsInput(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const seg of raw.split(/[\r\n,;]+/)) {
    const trimmed = seg.trim()
    if (!trimmed || seen.has(trimmed)) continue
    seen.add(trimmed)
    out.push(trimmed)
  }
  return out
}

export function AdminLlmProviders() {
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()

  const [error, setError] = useState<string | null>(null)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<LlmProvider | null>(null)

  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [modelsRaw, setModelsRaw] = useState('')
  const [priority, setPriority] = useState(100)
  const [inputPriceRaw, setInputPriceRaw] = useState('')
  const [outputPriceRaw, setOutputPriceRaw] = useState('')
  const [isDefault, setIsDefault] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['llmProviders'],
    queryFn: fetchLlmProviders,
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['llmProviders'] })
    void qc.invalidateQueries({ queryKey: ['availableLlmModels'] })
  }

  const openCreate = () => {
    setEditing(null)
    setName('')
    setBaseUrl('')
    setApiKey('')
    setModelsRaw('')
    setPriority(100)
    setInputPriceRaw('')
    setOutputPriceRaw('')
    setIsDefault(false)
    setFormError(null)
    setModalOpen(true)
  }

  const openEdit = (provider: LlmProvider) => {
    setEditing(provider)
    setName(provider.name)
    setBaseUrl(provider.base_url)
    setApiKey('')
    setModelsRaw((provider.models ?? []).join('\n'))
    setPriority(provider.priority)
    setInputPriceRaw(
      provider.input_price_usd_per_1k != null ? String(provider.input_price_usd_per_1k) : ''
    )
    setOutputPriceRaw(
      provider.output_price_usd_per_1k != null ? String(provider.output_price_usd_per_1k) : ''
    )
    setIsDefault(provider.is_default)
    setFormError(null)
    setModalOpen(true)
  }

  const saveMut = useMutation({
    mutationFn: async () => {
      const models = parseModelsInput(modelsRaw)
      const parsedIn = inputPriceRaw.trim() === '' ? null : Number(inputPriceRaw.trim())
      const parsedOut = outputPriceRaw.trim() === '' ? null : Number(outputPriceRaw.trim())
      const priceFields = {
        input_price_usd_per_1k: parsedIn !== null && Number.isFinite(parsedIn) ? parsedIn : null,
        output_price_usd_per_1k:
          parsedOut !== null && Number.isFinite(parsedOut) ? parsedOut : null,
      }
      if (editing) {
        return updateLlmProvider(editing.id, {
          name: name.trim(),
          base_url: baseUrl.trim(),
          ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
          models,
          priority,
          is_default: isDefault,
          ...priceFields,
        })
      }
      return createLlmProvider({
        name: name.trim(),
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
        models,
        priority,
        is_default: isDefault,
        enabled: true,
        ...priceFields,
      })
    },
    onSuccess: (saved) => {
      setModalOpen(false)
      toast.success(editing ? `已更新供应商「${saved.name}」` : `已添加供应商「${saved.name}」`)
      invalidate()
    },
    onError: (err) => setFormError(extractError(err)),
  })

  const probeMut = useMutation({
    mutationFn: (id: string) => probeLlmProvider(id),
    onSuccess: (res) => {
      if (res.ok) {
        toast.success(`探针连通正常（${res.latency_ms ?? 0} ms）`)
      } else {
        toast.error('连通性探针异常', res.error ?? '网关未就绪')
      }
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleMut = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      updateLlmProvider(id, { enabled }),
    onSuccess: (p) => {
      toast.success(p.enabled ? `已启用「${p.name}」` : `已停用「${p.name}」`)
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: (id: string) => deleteLlmProvider(id),
    onSuccess: () => {
      toast.success('已删除模型供应商')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const handleDelete = async (provider: LlmProvider) => {
    const ok = await confirm({
      title: `删除模型供应商「${provider.name}」？`,
      description: '删除后使用该供应商专属模型的 Agent 将回退至默认供应商或环境变量网关。',
      confirmText: '删除',
      tone: 'danger',
    })
    if (ok) deleteMut.mutate(provider.id)
  }

  if (isLoading) {
    return (
      <Card>
        <div className="space-y-3">
          <Skeleton className="h-4 w-36" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      </Card>
    )
  }

  const providers = data?.items ?? []
  const canSave =
    Boolean(name.trim()) &&
    baseUrl.trim().length >= 8 &&
    (Boolean(editing) || Boolean(apiKey.trim()))

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-ink">多模型供应商与连通性探针</h2>
          <p className="mt-1 text-xs text-ink-muted">
            统一管理多个 OpenAI 兼容模型网关，密钥经 Fernet
            加密存储永不回显；运行时自动优先路由至探针健康的供应商。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge tone="slate">{providers.length} 个供应商</Badge>
          <Button size="sm" variant="primary" leftIcon="plus" onClick={openCreate}>
            新增供应商
          </Button>
        </div>
      </div>

      {isError && (
        <ErrorBanner error="模型供应商加载失败" retry={() => void refetch()} className="mt-3" />
      )}
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mt-3" />}

      {!isError && providers.length === 0 ? (
        <EmptyState
          className="mt-4"
          icon="sparkles"
          title="尚未配置数据库模型供应商"
          description="当前正使用环境变量默认网关。新增供应商后可按模型动态分流并一键探测网关连通性与延迟。"
          action={
            <Button size="sm" variant="primary" leftIcon="plus" onClick={openCreate}>
              新增首个供应商
            </Button>
          }
        />
      ) : (
        <div className="mt-4 divide-y divide-line-subtle">
          {providers.map((p) => (
            <div key={p.id} className="flex flex-wrap items-start justify-between gap-3 py-3.5">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-ink">{p.name}</span>
                  <Badge tone={p.enabled ? 'emerald' : 'slate'} dot>
                    {p.enabled ? '启用中' : '已停用'}
                  </Badge>
                  {p.is_default && <Badge tone="brand">默认兜底网关</Badge>}
                  <Badge tone="slate">优先级 {p.priority}</Badge>
                  {p.last_probe_status === 'healthy' ? (
                    <Badge tone="emerald">
                      连通正常
                      {p.last_probe_latency_ms != null ? ` · ${p.last_probe_latency_ms}ms` : ''}
                    </Badge>
                  ) : p.last_probe_status === 'unhealthy' ? (
                    <Badge tone="rose">探针异常</Badge>
                  ) : (
                    <Badge tone="amber">未探测</Badge>
                  )}
                </div>

                <p className="mt-1 truncate font-mono text-xs text-ink-muted">
                  {p.base_url} · 密钥 {p.api_key_masked}
                  {p.input_price_usd_per_1k != null && p.output_price_usd_per_1k != null && (
                    <span>
                      {' '}
                      · 自定义单价 ${p.input_price_usd_per_1k} / ${p.output_price_usd_per_1k} per 1K
                    </span>
                  )}
                </p>

                {p.models.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {p.models.map((m) => (
                      <span
                        key={m}
                        className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[11px] text-ink-soft ring-1 ring-inset ring-line-subtle"
                      >
                        {m}
                      </span>
                    ))}
                  </div>
                )}

                {p.last_probe_error && (
                  <p className="mt-1 text-xs text-rose-600 dark:text-rose-400">
                    最近探针错误：{p.last_probe_error}
                  </p>
                )}
              </div>

              <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                <Button
                  size="sm"
                  variant="secondary"
                  loading={probeMut.isPending && probeMut.variables === p.id}
                  onClick={() => probeMut.mutate(p.id)}
                >
                  连通性探针
                </Button>
                <Button size="sm" variant="ghost" onClick={() => openEdit(p)}>
                  编辑
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => toggleMut.mutate({ id: p.id, enabled: !p.enabled })}
                >
                  {p.enabled ? '停用' : '启用'}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  tone="danger"
                  onClick={() => void handleDelete(p)}
                >
                  删除
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? `编辑供应商 · ${editing.name}` : '新增模型供应商'}
        description="支持任意 OpenAI 兼容网关（DeepSeek、通义百炼、智谱、月之暗面、自建 vLLM / LiteLLM 等）。"
        icon={
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-50 text-brand-600 ring-1 ring-inset ring-brand-100">
            <Icon name="sparkles" className="h-4 w-4" />
          </span>
        }
        footer={
          <>
            <Button variant="secondary" onClick={() => setModalOpen(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={saveMut.isPending}
              disabled={!canSave}
              onClick={() => saveMut.mutate()}
            >
              {editing ? '保存修改' : '创建供应商'}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          {formError && <ErrorBanner error={formError} onDismiss={() => setFormError(null)} />}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="供应商名称"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="如 DeepSeek 官方 / 通义百炼"
              maxLength={100}
              required
            />
            <NumberInput
              label="路由优先级"
              value={priority}
              onValueChange={setPriority}
              min={1}
              max={10000}
              hint="数字越小优先级越高（主网关填 10，备网关填 100）"
            />
          </div>

          <Input
            label="Base URL（OpenAI 兼容端点）"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://api.deepseek.com/v1"
            hint="禁止指向云元数据地址；尾斜杠会自动规范化"
            required
          />

          <Input
            label={editing ? `API Key（留空保持原密钥 ${editing.api_key_masked}）` : 'API Key'}
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            autoComplete="new-password"
            placeholder={editing ? '仅在轮换密钥时填写' : 'sk-...'}
            required={!editing}
          />

          <Textarea
            label="供应模型列表"
            value={modelsRaw}
            onChange={(e) => setModelsRaw(e.target.value)}
            rows={3}
            placeholder={'每行或逗号分隔模型名，例如：\nDeepseek-V4.1-Flash\nqwen-flash'}
            hint="Agent 配置选中这些模型时自动路由到本供应商，并自动出现在 Agent 模型下拉列表"
          />

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="输入单价（USD / 1K tokens，可选）"
              type="number"
              min="0"
              step="0.0001"
              value={inputPriceRaw}
              onChange={(e) => setInputPriceRaw(e.target.value)}
              placeholder="如 0.0002（留空用内置价目表）"
            />
            <Input
              label="输出单价（USD / 1K tokens，可选）"
              type="number"
              min="0"
              step="0.0001"
              value={outputPriceRaw}
              onChange={(e) => setOutputPriceRaw(e.target.value)}
              placeholder="如 0.0008（用于成本熔断与计费）"
            />
          </div>

          <label className="flex cursor-pointer items-center gap-2 text-ui text-ink-soft">
            <input
              type="checkbox"
              checked={isDefault}
              onChange={(e) => setIsDefault(e.target.checked)}
              className="h-4 w-4 accent-brand-600"
            />
            <span>设为默认兜底供应商（未命中具体模型名时使用）</span>
          </label>
        </div>
      </Modal>
    </Card>
  )
}
