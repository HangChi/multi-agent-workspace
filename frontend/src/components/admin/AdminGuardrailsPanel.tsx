/**
 * 管理端动态安全护栏策略中心面板（054）：策略 CRUD、实时试测与命中审计事件。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  createGuardrailPolicy,
  deleteGuardrailPolicy,
  fetchGuardrailEvents,
  fetchGuardrailPolicies,
  testGuardrailPolicies,
  updateGuardrailPolicy,
  type GuardrailAction,
  type GuardrailDirection,
  type GuardrailPatternType,
  type GuardrailScopeType,
  type GuardrailTestResult,
} from '../../api/governance'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { useToast } from '../ui/useToast'

const DIRECTION_LABEL: Record<string, string> = {
  outbound_input: '发往模型（输入）',
  outbound_output: '模型返回（输出防泄露）',
  tool_args: '工具参数',
}

const ACTION_LABEL: Record<string, string> = {
  warn: '仅告警',
  redact: '自动脱敏',
  block: '直接拦截',
}

export function AdminGuardrailsPanel() {
  const qc = useQueryClient()
  const toast = useToast()

  const [name, setName] = useState('')
  const [scopeType, setScopeType] = useState<GuardrailScopeType>('global')
  const [scopeId, setScopeId] = useState('')
  const [direction, setDirection] = useState<GuardrailDirection>('outbound_output')
  const [patternType, setPatternType] = useState<GuardrailPatternType>('keyword')
  const [pattern, setPattern] = useState('')
  const [action, setAction] = useState<GuardrailAction>('redact')
  const [replacement, setReplacement] = useState('[REDACTED_POLICY]')
  const [error, setError] = useState<string | null>(null)

  const [testText, setTestText] = useState('')
  const [testDirection, setTestDirection] = useState<GuardrailDirection>('outbound_output')
  const [testResult, setTestResult] = useState<GuardrailTestResult | null>(null)

  const { data: policies = [] } = useQuery({
    queryKey: ['admin', 'guardrails', 'policies'],
    queryFn: fetchGuardrailPolicies,
  })
  const { data: events = [] } = useQuery({
    queryKey: ['admin', 'guardrails', 'events'],
    queryFn: () => fetchGuardrailEvents(50),
  })

  const createMut = useMutation({
    mutationFn: createGuardrailPolicy,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['admin', 'guardrails'] })
      setName('')
      setPattern('')
      setScopeId('')
      setError(null)
      toast.success('护栏策略已创建')
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleMut = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      updateGuardrailPolicy(id, { enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['admin', 'guardrails'] }),
    onError: (err) => toast.error(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: deleteGuardrailPolicy,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['admin', 'guardrails'] })
      toast.success('护栏策略已删除')
    },
    onError: (err) => toast.error(extractError(err)),
  })

  const testMut = useMutation({
    mutationFn: () =>
      testGuardrailPolicies({
        text: testText,
        direction: testDirection,
        include_builtin: true,
      }),
    onSuccess: (res) => {
      setTestResult(res)
      setError(null)
    },
    onError: (err) => setError(extractError(err)),
  })

  return (
    <div className="space-y-4">
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      <div className="grid gap-4 lg:grid-cols-12">
        <Card className="space-y-3 p-4 lg:col-span-7">
          <h3 className="text-sm font-semibold text-ink">新建动态安全护栏策略</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              label="策略名称"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：内部项目代号输出脱敏"
            />
            <Select
              label="检测方向"
              value={direction}
              onChange={(e) => setDirection(e.target.value as GuardrailDirection)}
            >
              <option value="outbound_output">模型返回（输出防泄露）</option>
              <option value="outbound_input">发往模型（输入出站）</option>
              <option value="tool_args">工具参数</option>
            </Select>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <Select
              label="生效范围"
              value={scopeType}
              onChange={(e) => setScopeType(e.target.value as GuardrailScopeType)}
            >
              <option value="global">全公司全局</option>
              <option value="department">指定部门</option>
              <option value="agent">指定 Agent</option>
            </Select>
            <Select
              label="匹配方式"
              value={patternType}
              onChange={(e) => setPatternType(e.target.value as GuardrailPatternType)}
            >
              <option value="keyword">关键词（不区分大小写）</option>
              <option value="regex">正则表达式（防 ReDoS）</option>
            </Select>
            <Select
              label="处置动作"
              value={action}
              onChange={(e) => setAction(e.target.value as GuardrailAction)}
            >
              <option value="redact">自动脱敏</option>
              <option value="block">直接拦截</option>
              <option value="warn">仅告警留证</option>
            </Select>
          </div>
          {scopeType !== 'global' && (
            <Input
              label={scopeType === 'department' ? '部门 ID' : 'Agent ID'}
              value={scopeId}
              onChange={(e) => setScopeId(e.target.value)}
              placeholder="输入目标 UUID"
            />
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              label="敏感词或正则表达式"
              value={pattern}
              onChange={(e) => setPattern(e.target.value)}
              placeholder="例如：PROJECT-OMEGA-\\d+"
            />
            <Input
              label="脱敏替换掩码"
              value={replacement}
              onChange={(e) => setReplacement(e.target.value)}
              placeholder="[REDACTED_POLICY]"
            />
          </div>
          <div className="flex justify-end">
            <Button
              size="sm"
              variant="primary"
              loading={createMut.isPending}
              disabled={!name.trim() || !pattern.trim()}
              onClick={() =>
                createMut.mutate({
                  name: name.trim(),
                  scope_type: scopeType,
                  scope_id: scopeType === 'global' ? null : scopeId.trim() || null,
                  direction,
                  pattern_type: patternType,
                  pattern: pattern.trim(),
                  action,
                  replacement: replacement.trim() || '[REDACTED_POLICY]',
                })
              }
            >
              保存策略
            </Button>
          </div>
        </Card>

        <Card className="space-y-3 p-4 lg:col-span-5">
          <h3 className="text-sm font-semibold text-ink">实时策略测试（零成本 Dry-Run）</h3>
          <Select
            label="测试方向"
            value={testDirection}
            onChange={(e) => setTestDirection(e.target.value as GuardrailDirection)}
          >
            <option value="outbound_output">模型返回（输出防泄露）</option>
            <option value="outbound_input">发往模型（输入出站）</option>
            <option value="tool_args">工具参数</option>
          </Select>
          <Textarea
            label="样例文本"
            rows={3}
            value={testText}
            onChange={(e) => setTestText(e.target.value)}
            placeholder="输入包含手机号、密钥或自定义敏感词的文本以验证脱敏/拦截效果"
          />
          <div className="flex justify-end">
            <Button
              size="sm"
              variant="secondary"
              disabled={!testText.trim()}
              loading={testMut.isPending}
              onClick={() => testMut.mutate()}
            >
              执行策略测试
            </Button>
          </div>
          {testResult && (
            <div className="space-y-1.5 rounded-lg border border-line bg-surface-muted/40 p-2.5 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-ink">测试结果</span>
                <Badge
                  tone={testResult.blocked ? 'rose' : testResult.hits.length ? 'amber' : 'emerald'}
                >
                  {testResult.blocked
                    ? '已拦截'
                    : testResult.hits.length
                      ? `命中 ${testResult.hits.length} 条规则`
                      : '放行'}
                </Badge>
              </div>
              <p className="whitespace-pre-wrap font-mono text-micro text-ink-soft">
                {testResult.result_text}
              </p>
            </div>
          )}
        </Card>
      </div>

      <Card className="space-y-3 p-4">
        <h3 className="text-sm font-semibold text-ink">已配置策略（{policies.length}）</h3>
        {policies.length === 0 ? (
          <p className="text-xs text-ink-faint">
            尚未配置自定义护栏策略（内置 PII/密钥脱敏与高危命令拦截持续生效）。
          </p>
        ) : (
          <div className="space-y-2">
            {policies.map((p) => (
              <div
                key={p.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line p-2.5 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-semibold text-ink">{p.name}</span>
                    <Badge tone="sky">{DIRECTION_LABEL[p.direction] ?? p.direction}</Badge>
                    <Badge
                      tone={
                        p.action === 'block' ? 'rose' : p.action === 'redact' ? 'amber' : 'slate'
                      }
                    >
                      {ACTION_LABEL[p.action] ?? p.action}
                    </Badge>
                    <Badge tone={p.enabled ? 'emerald' : 'slate'}>
                      {p.enabled ? '启用' : '停用'}
                    </Badge>
                  </div>
                  <p className="mt-1 font-mono text-micro text-ink-muted">
                    [{p.pattern_type}] {p.pattern} → {p.replacement}
                  </p>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => toggleMut.mutate({ id: p.id, enabled: !p.enabled })}
                  >
                    {p.enabled ? '停用' : '启用'}
                  </Button>
                  <Button size="xs" variant="ghost" onClick={() => deleteMut.mutate(p.id)}>
                    删除
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card className="space-y-2 p-4">
        <h3 className="text-sm font-semibold text-ink">近期护栏命中审计（{events.length}）</h3>
        {events.length === 0 ? (
          <p className="text-xs text-ink-faint">暂无护栏命中记录。</p>
        ) : (
          <div className="max-h-56 overflow-y-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-line text-micro text-ink-muted">
                <tr>
                  <th className="py-1.5">规则</th>
                  <th className="py-1.5">方向</th>
                  <th className="py-1.5">动作</th>
                  <th className="py-1.5">脱敏摘要</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line-subtle">
                {events.map((ev) => (
                  <tr key={ev.id}>
                    <td className="py-1.5 font-medium text-ink">{ev.rule_name}</td>
                    <td className="py-1.5 text-ink-muted">
                      {DIRECTION_LABEL[ev.direction] ?? ev.direction}
                    </td>
                    <td className="py-1.5">
                      <Badge tone={ev.action === 'block' ? 'rose' : 'amber'}>
                        {ACTION_LABEL[ev.action] ?? ev.action}
                      </Badge>
                    </td>
                    <td className="max-w-xs truncate py-1.5 font-mono text-micro text-ink-muted">
                      {ev.sample_preview || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
