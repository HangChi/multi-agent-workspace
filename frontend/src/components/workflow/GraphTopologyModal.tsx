/**
 * 可视化有向图与循环条件拓扑编辑器（037）。
 *
 * 支持：
 * - SVG 实时拓扑预览（使用三次贝塞尔曲线绘制正向分支边与反向循环回边）；
 * - 一键套用「起草 ⇄ 评审」多轮打回循环模板或「并行分支 ⊕ 汇聚」子图模板；
 * - 节点配置（ID、名称、绑定 Agent、汇聚模式 any/all、最大重入次数 max_visits、入口勾选）；
 * - 条件边配置（always / contains / not_contains / regex / llm_judge / otherwise）与全局 max_steps 熔断阈值。
 */

import { useMemo, useState } from 'react'

import {
  dryRunGraphNode,
  type Agent,
  type GraphConditionKind,
  type GraphEdgeDef,
  type GraphNodeSpec,
  type GraphNodeType,
  type WorkflowDryRunResult,
  type WorkflowGraphSpec,
} from '../../api/endpoints'
import { extractError } from '../../api/client'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { computeBezier, formatGraphEdgeLabel } from './workflowGraph'

const CONDITION_OPTIONS: { value: GraphConditionKind; label: string; needsValue: boolean }[] = [
  { value: 'always', label: '无条件直达', needsValue: false },
  { value: 'contains', label: '包含关键词（不区分大小写）', needsValue: true },
  { value: 'not_contains', label: '不包含关键词', needsValue: true },
  { value: 'regex', label: '正则表达式匹配', needsValue: true },
  { value: 'json_path', label: 'JSON 路径表达式（零 LLM 确定性路由）', needsValue: true },
  { value: 'llm_judge', label: 'LLM 语义裁判（自然语言规则）', needsValue: true },
  { value: 'otherwise', label: '否则兜底（同源其他条件未命中）', needsValue: false },
]

const NODE_TYPE_OPTIONS: { value: GraphNodeType; label: string; shortTag: string }[] = [
  { value: 'agent', label: 'Agent 节点（LLM）', shortTag: '' },
  { value: 'http', label: 'HTTP 调用（零 LLM）', shortTag: 'HTTP' },
  { value: 'transform', label: '数据转换（零 LLM）', shortTag: '转换' },
  { value: 'approval', label: '人工审批门禁（零 LLM）', shortTag: '审批' },
]

function defaultNodeConfig(type: GraphNodeType): Record<string, unknown> | null {
  if (type === 'http') {
    return { method: 'GET', url: 'https://api.example.com/status', timeout_seconds: 15 }
  }
  if (type === 'transform') {
    return { mode: 'template', template: '{{upstream}}' }
  }
  if (type === 'approval') {
    return { prompt: '请审核上游产出并确认是否放行', form_fields: [] }
  }
  return null
}

export interface GraphTopologyModalProps {
  open: boolean
  groupName: string
  agents: Agent[]
  initialSpec: WorkflowGraphSpec | null | undefined
  saving: boolean
  onClose: () => void
  onSave: (spec: WorkflowGraphSpec) => Promise<void> | void
}

function buildDefaultSpec(agents: Agent[]): WorkflowGraphSpec {
  if (agents.length === 0) {
    return { nodes: [], edges: [], entry_node_ids: [], max_steps: 10 }
  }
  const first = agents[0]
  const second = agents[1]
  if (!second) {
    return {
      nodes: [
        { id: 'step_1', agent_id: first.id, label: first.name, join_mode: 'any', max_visits: 3 },
      ],
      edges: [],
      entry_node_ids: ['step_1'],
      max_steps: 10,
    }
  }
  return {
    nodes: [
      { id: 'step_1', agent_id: first.id, label: first.name, join_mode: 'any', max_visits: 3 },
      { id: 'step_2', agent_id: second.id, label: second.name, join_mode: 'any', max_visits: 3 },
    ],
    edges: [{ source: 'step_1', target: 'step_2', condition: { kind: 'always' } }],
    entry_node_ids: ['step_1'],
    max_steps: 10,
  }
}

export function GraphTopologyModal({
  open,
  groupName,
  agents,
  initialSpec,
  saving,
  onClose,
  onSave,
}: GraphTopologyModalProps) {
  const seed = useMemo(
    () => (initialSpec && initialSpec.nodes.length > 0 ? initialSpec : buildDefaultSpec(agents)),
    [initialSpec, agents]
  )

  const [nodes, setNodes] = useState<GraphNodeSpec[]>(seed.nodes)
  const [edges, setEdges] = useState<GraphEdgeDef[]>(seed.edges)
  const [entryIds, setEntryIds] = useState<string[]>(seed.entry_node_ids)
  const [maxSteps, setMaxSteps] = useState<number>(seed.max_steps || 10)
  const [onLimit, setOnLimit] = useState<'fail' | 'complete_with_last'>(seed.on_limit ?? 'fail')
  const [localError, setLocalError] = useState<string | null>(null)
  const [dryNodeId, setDryNodeId] = useState<string>(seed.nodes[0]?.id ?? '')
  const [dryMockOutput, setDryMockOutput] = useState<string>(
    '{"decision": "approved", "score": 92}'
  )
  const [dryRunning, setDryRunning] = useState(false)
  const [dryResult, setDryResult] = useState<WorkflowDryRunResult | null>(null)

  const handleDryRun = async () => {
    const targetNode = nodes.some((n) => n.id === dryNodeId) ? dryNodeId : nodes[0]?.id
    if (!targetNode) return
    setLocalError(null)
    setDryRunning(true)
    try {
      const res = await dryRunGraphNode({
        graph_spec: {
          nodes,
          edges,
          entry_node_ids: entryIds.length ? entryIds : [nodes[0].id],
          max_steps: maxSteps,
          on_limit: onLimit,
        },
        node_id: targetNode,
        mock_output: dryMockOutput,
      })
      setDryResult(res)
    } catch (err) {
      setLocalError(extractError(err))
    } finally {
      setDryRunning(false)
    }
  }

  const applyCyclicReviewPreset = () => {
    if (agents.length < 2) {
      setLocalError('至少需要 2 个活跃 Agent 才能套用「起草 ⇄ 评审」循环模板')
      return
    }
    const [drafter, reviewer, publisher] = agents
    const nextNodes: GraphNodeSpec[] = [
      { id: 'draft', agent_id: drafter.id, label: '起草方案', join_mode: 'any', max_visits: 3 },
      { id: 'review', agent_id: reviewer.id, label: '质量评审', join_mode: 'any', max_visits: 3 },
    ]
    const nextEdges: GraphEdgeDef[] = [
      { source: 'draft', target: 'review', label: '提交评审', condition: { kind: 'always' } },
      {
        source: 'review',
        target: 'draft',
        label: '打回修改',
        condition: { kind: 'contains', value: 'NEEDS_REVISION' },
      },
    ]
    if (publisher) {
      nextNodes.push({
        id: 'publish',
        agent_id: publisher.id,
        label: '定稿发布',
        join_mode: 'any',
        max_visits: 1,
      })
      nextEdges.push({
        source: 'review',
        target: 'publish',
        label: '评审通过',
        condition: { kind: 'otherwise' },
      })
    }
    setNodes(nextNodes)
    setEdges(nextEdges)
    setEntryIds(['draft'])
    setMaxSteps(10)
    setLocalError(null)
  }

  const addNode = (nodeType: GraphNodeType = 'agent') => {
    const fallbackAgent = agents[nodes.length % Math.max(1, agents.length)]
    if (nodeType === 'agent' && !fallbackAgent) return
    const nextIdx = nodes.length + 1
    let candidateId = nodeType === 'agent' ? `node_${nextIdx}` : `${nodeType}_${nextIdx}`
    while (nodes.some((n) => n.id === candidateId)) {
      candidateId = `${candidateId}_x`
    }
    const defaultLabel =
      nodeType === 'agent'
        ? (fallbackAgent?.name ?? candidateId)
        : nodeType === 'http'
          ? 'HTTP 调用'
          : nodeType === 'transform'
            ? '数据转换'
            : '人工审批'
    setNodes((prev) => [
      ...prev,
      {
        id: candidateId,
        node_type: nodeType,
        agent_id: nodeType === 'agent' ? (fallbackAgent?.id ?? null) : null,
        label: defaultLabel,
        join_mode: 'any',
        max_visits: 3,
        node_config: defaultNodeConfig(nodeType),
      },
    ])
  }

  const removeNode = (nodeId: string) => {
    setNodes((prev) => prev.filter((n) => n.id !== nodeId))
    setEdges((prev) => prev.filter((e) => e.source !== nodeId && e.target !== nodeId))
    setEntryIds((prev) => prev.filter((id) => id !== nodeId))
  }

  const addEdge = () => {
    if (nodes.length < 1) return
    const src = nodes[0].id
    const dst = (nodes[1] ?? nodes[0]).id
    setEdges((prev) => [
      ...prev,
      {
        source: src,
        target: dst,
        condition: {
          kind: src === dst ? 'contains' : 'always',
          value: src === dst ? 'RETRY' : null,
        },
      },
    ])
  }

  const toggleEntry = (nodeId: string) => {
    setEntryIds((prev) =>
      prev.includes(nodeId) ? prev.filter((id) => id !== nodeId) : [...prev, nodeId]
    )
  }

  const previewLayout = useMemo(() => {
    const coords = new Map<string, { x: number; y: number }>()
    nodes.forEach((n, idx) => {
      coords.set(n.id, { x: 70 + idx * 175, y: 78 })
    })
    return {
      coords,
      width: Math.max(520, nodes.length * 175 + 80),
      height: 168,
    }
  }, [nodes])

  const handleSubmit = async () => {
    setLocalError(null)
    if (nodes.length === 0) {
      setLocalError('请至少添加 1 个图节点')
      return
    }
    try {
      await onSave({
        nodes,
        edges,
        entry_node_ids: entryIds,
        max_steps: Math.min(30, Math.max(1, Number(maxSteps) || 10)),
        on_limit: onLimit,
      })
    } catch (err) {
      setLocalError(extractError(err))
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={`配置图拓扑 · ${groupName}`}
      description="支持条件分支路由、多分支汇聚（join_mode=all）及带最大重入熔断的多轮循环评审。"
      size="lg"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            取消
          </Button>
          <Button variant="primary" loading={saving} onClick={() => void handleSubmit()}>
            保存图拓扑
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {localError && <ErrorBanner error={localError} onDismiss={() => setLocalError(null)} />}

        {/* 快捷模板与全局熔断参数 */}
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-surface-muted/60 px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="xs"
              variant="secondary"
              onClick={applyCyclicReviewPreset}
              disabled={agents.length < 2}
            >
              套用「起草 ⇄ 评审」循环模板
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-ink-soft">
            <label className="inline-flex items-center gap-1.5">
              <span>总步数上限</span>
              <input
                type="number"
                min={1}
                max={30}
                aria-label="全图总步数上限"
                value={maxSteps}
                onChange={(e) => setMaxSteps(Number(e.target.value) || 10)}
                className="h-7 w-16 rounded border border-line bg-surface px-2 font-mono text-xs text-ink"
              />
            </label>
            <label className="inline-flex items-center gap-1.5">
              <span>超限策略</span>
              <select
                aria-label="图超限处理策略"
                value={onLimit}
                onChange={(e) => setOnLimit(e.target.value as 'fail' | 'complete_with_last')}
                className="h-7 rounded border border-line bg-surface px-2 text-xs text-ink"
              >
                <option value="fail">中止并报错 (fail)</option>
                <option value="complete_with_last">保留末次产出收口 (complete_with_last)</option>
              </select>
            </label>
          </div>
        </div>

        {/* SVG 可视化拓扑预览 */}
        <div className="overflow-x-auto rounded-lg border border-line bg-surface-subtle/50 p-2">
          <svg
            width={previewLayout.width}
            height={previewLayout.height}
            className="block text-ink"
            aria-label="图拓扑预览"
          >
            {edges.map((edge, idx) => {
              const s = previewLayout.coords.get(edge.source)
              const t = previewLayout.coords.get(edge.target)
              if (!s || !t) return null
              const isBack = t.x <= s.x
              const { d, mx, my } = computeBezier(
                s.x + 48,
                isBack ? s.y + 18 : s.y,
                t.x - 48,
                isBack ? t.y + 18 : t.y
              )
              const label = formatGraphEdgeLabel(edge)
              return (
                <g key={`preview-edge-${idx}`}>
                  <path
                    d={d}
                    fill="none"
                    stroke={isBack ? '#d97706' : '#2563eb'}
                    strokeWidth={1.75}
                    strokeDasharray={isBack ? '4 3' : undefined}
                  />
                  <text
                    x={mx}
                    y={isBack ? my + 14 : my - 8}
                    textAnchor="middle"
                    className="fill-current text-[10px]"
                  >
                    {label}
                  </text>
                </g>
              )
            })}
            {nodes.map((node) => {
              const p = previewLayout.coords.get(node.id)
              if (!p) return null
              const isEntry = entryIds.includes(node.id)
              return (
                <g
                  key={`preview-node-${node.id}`}
                  transform={`translate(${p.x - 48}, ${p.y - 22})`}
                >
                  <rect
                    width={96}
                    height={44}
                    rx={8}
                    fill="currentColor"
                    fillOpacity={0.06}
                    stroke={isEntry ? '#059669' : '#64748b'}
                    strokeWidth={isEntry ? 2 : 1.2}
                  />
                  <text
                    x={48}
                    y={19}
                    textAnchor="middle"
                    className="fill-current text-[11px] font-semibold"
                  >
                    {(node.label || node.id).slice(0, 8)}
                  </text>
                  <text
                    x={48}
                    y={34}
                    textAnchor="middle"
                    className="fill-current text-[9px] opacity-70"
                  >
                    {isEntry ? '★入口 · ' : ''}
                    {node.node_type && node.node_type !== 'agent'
                      ? `${NODE_TYPE_OPTIONS.find((o) => o.value === node.node_type)?.shortTag ?? node.node_type} · `
                      : ''}
                    ≤{node.max_visits ?? 3}轮
                  </text>
                </g>
              )
            })}
          </svg>
        </div>

        {/* 节点列表 */}
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-semibold text-ink">节点定义（{nodes.length}）</span>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                size="xs"
                variant="secondary"
                leftIcon="plus"
                onClick={() => addNode('agent')}
              >
                添加 Agent 节点
              </Button>
              <Button size="xs" variant="ghost" onClick={() => addNode('http')}>
                + HTTP 节点
              </Button>
              <Button size="xs" variant="ghost" onClick={() => addNode('transform')}>
                + 数据转换
              </Button>
              <Button size="xs" variant="ghost" onClick={() => addNode('approval')}>
                + 人工审批
              </Button>
            </div>
          </div>
          {nodes.map((node, idx) => {
            const nodeType: GraphNodeType = node.node_type ?? 'agent'
            const nodeCfg = (node.node_config ?? {}) as Record<string, unknown>
            const updateCfg = (patch: Record<string, unknown>) =>
              setNodes((prev) =>
                prev.map((item, i) =>
                  i === idx
                    ? { ...item, node_config: { ...(item.node_config ?? {}), ...patch } }
                    : item
                )
              )
            return (
              <div
                key={`${node.id}-${idx}`}
                className="grid grid-cols-1 gap-2 rounded-lg border border-line bg-surface p-2.5 sm:grid-cols-12 sm:items-center"
              >
                <div className="sm:col-span-2">
                  <Input
                    controlSize="sm"
                    aria-label={`节点 ${idx + 1} ID`}
                    value={node.id}
                    placeholder="节点 ID"
                    onChange={(e) => {
                      const newId = e.target.value.trim()
                      const oldId = node.id
                      setNodes((prev) =>
                        prev.map((item, i) => (i === idx ? { ...item, id: newId } : item))
                      )
                      if (newId && oldId !== newId) {
                        setEdges((prev) =>
                          prev.map((ed) => ({
                            ...ed,
                            source: ed.source === oldId ? newId : ed.source,
                            target: ed.target === oldId ? newId : ed.target,
                          }))
                        )
                        setEntryIds((prev) => prev.map((id) => (id === oldId ? newId : id)))
                      }
                    }}
                  />
                </div>
                <div className="sm:col-span-2">
                  <Input
                    controlSize="sm"
                    aria-label={`节点 ${idx + 1} 名称`}
                    value={node.label ?? ''}
                    placeholder="显示名称"
                    onChange={(e) =>
                      setNodes((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, label: e.target.value } : item
                        )
                      )
                    }
                  />
                </div>
                <div className="sm:col-span-2">
                  <Select
                    controlSize="sm"
                    aria-label={`节点 ${idx + 1} 类型`}
                    value={nodeType}
                    onChange={(e) => {
                      const nextType = e.target.value as GraphNodeType
                      setNodes((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? {
                                ...item,
                                node_type: nextType,
                                agent_id:
                                  nextType === 'agent'
                                    ? (item.agent_id ?? agents[0]?.id ?? null)
                                    : null,
                                node_config: defaultNodeConfig(nextType),
                              }
                            : item
                        )
                      )
                    }}
                  >
                    {NODE_TYPE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </Select>
                </div>
                <div className="sm:col-span-2">
                  {nodeType === 'agent' ? (
                    <Select
                      controlSize="sm"
                      aria-label={`节点 ${idx + 1} Agent`}
                      value={node.agent_id ?? ''}
                      onChange={(e) =>
                        setNodes((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, agent_id: e.target.value } : item
                          )
                        )
                      }
                    >
                      {agents.map((ag) => (
                        <option key={ag.id} value={ag.id}>
                          {ag.name}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <Badge tone="sky">零 LLM 确定性</Badge>
                  )}
                </div>
                <div className="sm:col-span-2">
                  <Select
                    controlSize="sm"
                    aria-label={`节点 ${idx + 1} 汇聚模式`}
                    value={node.join_mode ?? 'any'}
                    onChange={(e) =>
                      setNodes((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, join_mode: e.target.value as 'any' | 'all' } : item
                        )
                      )
                    }
                  >
                    <option value="any">任一到达触发</option>
                    <option value="all">全部前置汇聚</option>
                  </Select>
                </div>
                <div className="flex items-center justify-between gap-1.5 sm:col-span-2">
                  <label className="inline-flex cursor-pointer items-center gap-1 text-xs text-ink-soft">
                    <input
                      type="checkbox"
                      checked={entryIds.includes(node.id)}
                      onChange={() => toggleEntry(node.id)}
                    />
                    <span>入口</span>
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={10}
                    title="单节点最大重入轮次"
                    aria-label={`节点 ${idx + 1} 最大轮次`}
                    value={node.max_visits ?? 3}
                    onChange={(e) =>
                      setNodes((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? {
                                ...item,
                                max_visits: Math.max(1, Math.min(10, Number(e.target.value) || 1)),
                              }
                            : item
                        )
                      )
                    }
                    className="h-7 w-12 rounded border border-line bg-surface px-1.5 font-mono text-xs"
                  />
                  <button
                    type="button"
                    onClick={() => removeNode(node.id)}
                    className="text-xs text-rose-600 hover:underline"
                  >
                    删
                  </button>
                </div>
                {nodeType === 'http' && (
                  <div className="grid grid-cols-1 gap-2 rounded-md bg-surface-muted/50 p-2 sm:col-span-12 sm:grid-cols-12">
                    <div className="sm:col-span-3">
                      <Select
                        controlSize="sm"
                        aria-label={`节点 ${idx + 1} HTTP 方法`}
                        value={String(nodeCfg.method ?? 'GET')}
                        onChange={(e) => updateCfg({ method: e.target.value })}
                      >
                        {['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => (
                          <option key={m} value={m}>
                            {m}
                          </option>
                        ))}
                      </Select>
                    </div>
                    <div className="sm:col-span-9">
                      <Input
                        controlSize="sm"
                        aria-label={`节点 ${idx + 1} HTTP URL`}
                        value={String(nodeCfg.url ?? '')}
                        placeholder="https://api.example.com/v1/resource（支持 {{upstream.id}} 插值）"
                        onChange={(e) => updateCfg({ url: e.target.value })}
                      />
                    </div>
                    <div className="sm:col-span-12">
                      <Input
                        controlSize="sm"
                        aria-label={`节点 ${idx + 1} HTTP 请求体模板`}
                        value={String(nodeCfg.body_template ?? '')}
                        placeholder='可选 JSON 请求体模板，例如 {"summary": "{{upstream}}"}'
                        onChange={(e) => updateCfg({ body_template: e.target.value })}
                      />
                    </div>
                  </div>
                )}
                {nodeType === 'transform' && (
                  <div className="grid grid-cols-1 gap-2 rounded-md bg-surface-muted/50 p-2 sm:col-span-12 sm:grid-cols-12">
                    <div className="sm:col-span-4">
                      <Select
                        controlSize="sm"
                        aria-label={`节点 ${idx + 1} 转换模式`}
                        value={String(nodeCfg.mode ?? 'template')}
                        onChange={(e) => {
                          const mode = e.target.value
                          if (mode === 'json_extract') {
                            updateCfg({ mode, mapping: { result: 'status' } })
                          } else if (mode === 'python_sandbox') {
                            updateCfg({
                              mode,
                              script:
                                'import json\ndata = json.load(open("/workspace/inputs/upstream.json"))\nprint(json.dumps({"ok": True}))',
                            })
                          } else {
                            updateCfg({ mode, template: '{{upstream}}' })
                          }
                        }}
                      >
                        <option value="template">文本模板拼装</option>
                        <option value="json_extract">JSON 字段抽取</option>
                        <option value="python_sandbox">隔离沙箱 Python 脚本</option>
                      </Select>
                    </div>
                    <div className="sm:col-span-8">
                      {String(nodeCfg.mode ?? 'template') === 'json_extract' ? (
                        <Input
                          controlSize="sm"
                          aria-label={`节点 ${idx + 1} JSON 映射`}
                          value={JSON.stringify(nodeCfg.mapping ?? {})}
                          placeholder='JSON 映射，如 {"ticket_id":"body.id","score":"body.score"}'
                          onChange={(e) => {
                            try {
                              const parsed = JSON.parse(e.target.value)
                              if (parsed && typeof parsed === 'object') {
                                updateCfg({ mapping: parsed })
                              }
                            } catch {
                              // 等待输入完整 JSON
                            }
                          }}
                        />
                      ) : String(nodeCfg.mode ?? 'template') === 'python_sandbox' ? (
                        <Textarea
                          rows={2}
                          aria-label={`节点 ${idx + 1} 沙箱脚本`}
                          value={String(nodeCfg.script ?? '')}
                          placeholder="在隔离 Docker 沙箱运行，读取 /workspace/inputs/upstream.json 并打印 JSON"
                          onChange={(e) => updateCfg({ script: e.target.value })}
                        />
                      ) : (
                        <Input
                          controlSize="sm"
                          aria-label={`节点 ${idx + 1} 转换模板`}
                          value={String(nodeCfg.template ?? '')}
                          placeholder="支持 {{input}} / {{upstream}} / {{upstream.key}}"
                          onChange={(e) => updateCfg({ template: e.target.value })}
                        />
                      )}
                    </div>
                  </div>
                )}
                {nodeType === 'approval' && (
                  <div className="rounded-md bg-surface-muted/50 p-2 sm:col-span-12">
                    <Input
                      controlSize="sm"
                      aria-label={`节点 ${idx + 1} 审批提示`}
                      value={String(nodeCfg.prompt ?? '')}
                      placeholder="请审批上游方案是否允许继续（审批后自动输出 decision==approved|rejected）"
                      onChange={(e) => updateCfg({ prompt: e.target.value })}
                    />
                  </div>
                )}
                <div className="grid grid-cols-1 gap-2 sm:col-span-12 sm:grid-cols-2">
                  <Input
                    controlSize="sm"
                    aria-label={`节点 ${idx + 1} 专属提示词追加`}
                    value={node.prompt_appendix ?? ''}
                    placeholder="可选：节点专属提示词追加（复用同一 Agent 承担不同职责）"
                    maxLength={2000}
                    onChange={(e) =>
                      setNodes((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, prompt_appendix: e.target.value || null } : item
                        )
                      )
                    }
                  />
                  {node.join_mode === 'all' && (
                    <Input
                      controlSize="sm"
                      aria-label={`节点 ${idx + 1} 汇聚前置节点`}
                      value={(node.join_sources ?? []).join(', ')}
                      placeholder="可选汇聚前驱 ID（逗号分隔，留空默认等待全部入边）"
                      onChange={(e) => {
                        const parsed = e.target.value
                          .split(',')
                          .map((s) => s.trim())
                          .filter(Boolean)
                        setNodes((prev) =>
                          prev.map((item, i) =>
                            i === idx
                              ? { ...item, join_sources: parsed.length > 0 ? parsed : null }
                              : item
                          )
                        )
                      }}
                    />
                  )}
                </div>
              </div>
            )
          })}
        </div>

        {/* 有向条件边列表 */}
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-ink">
              有向条件边（{edges.length}） <Badge tone="slate">支持回边构造循环互评</Badge>
            </span>
            <Button size="xs" variant="secondary" leftIcon="plus" onClick={addEdge}>
              添加连线
            </Button>
          </div>
          {edges.map((edge, idx) => {
            const condKind = edge.condition?.kind ?? 'always'
            const needsVal =
              CONDITION_OPTIONS.find((c) => c.value === condKind)?.needsValue ?? false
            return (
              <div
                key={`edge-row-${idx}`}
                className="grid grid-cols-1 gap-2 rounded-lg border border-line bg-surface p-2.5 sm:grid-cols-12 sm:items-center"
              >
                <div className="sm:col-span-2">
                  <Select
                    controlSize="sm"
                    aria-label={`连线 ${idx + 1} 起点`}
                    value={edge.source}
                    onChange={(e) =>
                      setEdges((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, source: e.target.value } : item
                        )
                      )
                    }
                  >
                    {nodes.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.label || n.id}
                      </option>
                    ))}
                  </Select>
                </div>
                <div className="sm:col-span-2">
                  <Select
                    controlSize="sm"
                    aria-label={`连线 ${idx + 1} 终点`}
                    value={edge.target}
                    onChange={(e) =>
                      setEdges((prev) =>
                        prev.map((item, i) =>
                          i === idx ? { ...item, target: e.target.value } : item
                        )
                      )
                    }
                  >
                    {nodes.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.label || n.id}
                      </option>
                    ))}
                  </Select>
                </div>
                <div className="sm:col-span-4">
                  <Select
                    controlSize="sm"
                    aria-label={`连线 ${idx + 1} 条件`}
                    value={condKind}
                    onChange={(e) => {
                      const nextKind = e.target.value as GraphConditionKind
                      setEdges((prev) =>
                        prev.map((item, i) =>
                          i === idx
                            ? {
                                ...item,
                                condition: {
                                  kind: nextKind,
                                  value: CONDITION_OPTIONS.find((c) => c.value === nextKind)
                                    ?.needsValue
                                    ? (item.condition?.value ?? '')
                                    : null,
                                },
                              }
                            : item
                        )
                      )
                    }}
                  >
                    {CONDITION_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </Select>
                </div>
                <div className="sm:col-span-3">
                  {needsVal ? (
                    <Input
                      controlSize="sm"
                      aria-label={`连线 ${idx + 1} 条件值`}
                      placeholder={
                        condKind === 'llm_judge'
                          ? '如：是否需要补充安全评审'
                          : condKind === 'json_path'
                            ? '如：score >= 85 或 decision == approve'
                            : condKind === 'regex'
                              ? '如：PASS|APPROVED'
                              : '匹配关键词'
                      }
                      value={edge.condition?.value ?? ''}
                      onChange={(e) =>
                        setEdges((prev) =>
                          prev.map((item, i) =>
                            i === idx
                              ? {
                                  ...item,
                                  condition: { kind: condKind, value: e.target.value },
                                }
                              : item
                          )
                        )
                      }
                    />
                  ) : (
                    <Input
                      controlSize="sm"
                      aria-label={`连线 ${idx + 1} 标签`}
                      placeholder="可选边标签"
                      value={edge.label ?? ''}
                      onChange={(e) =>
                        setEdges((prev) =>
                          prev.map((item, i) =>
                            i === idx ? { ...item, label: e.target.value } : item
                          )
                        )
                      }
                    />
                  )}
                </div>
                <div className="flex justify-end sm:col-span-1">
                  <button
                    type="button"
                    onClick={() => setEdges((prev) => prev.filter((_, i) => i !== idx))}
                    className="text-xs text-rose-600 hover:underline"
                  >
                    删除
                  </button>
                </div>
              </div>
            )
          })}
        </div>

        {/* 049：单节点 Dry-Run 试跑器（零 LLM 成本验证条件边路由） */}
        <div className="space-y-3 rounded-xl border border-brand-200/70 bg-surface-brand/30 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-xs font-semibold text-ink">单节点试跑（Dry-Run 条件路由验证）</p>
              <p className="text-[11px] text-ink-muted">
                输入 Mock 文本或 JSON，无需建真实需求即可立即验证该节点全部出边条件命中结果。
              </p>
            </div>
            <Button
              size="xs"
              variant="primary"
              loading={dryRunning}
              disabled={nodes.length === 0}
              onClick={() => void handleDryRun()}
            >
              试跑条件路由
            </Button>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-[180px_1fr]">
            <Select
              label="试跑节点"
              value={dryNodeId || nodes[0]?.id || ''}
              onChange={(e) => setDryNodeId(e.target.value)}
            >
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.label || n.id} ({n.id})
                </option>
              ))}
            </Select>
            <Textarea
              label="Mock 节点输出（纯文本或 JSON）"
              rows={2}
              value={dryMockOutput}
              onChange={(e) => setDryMockOutput(e.target.value)}
              className="font-mono text-xs"
            />
          </div>
          {dryResult && (
            <div className="space-y-1.5 border-t border-line-subtle pt-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-medium text-ink">命中下游节点：</span>
                {dryResult.matched_targets.length > 0 ? (
                  dryResult.matched_targets.map((t) => (
                    <Badge key={t} tone="emerald">
                      {t}
                    </Badge>
                  ))
                ) : (
                  <Badge tone="amber">无命中（流程将在本节点收口）</Badge>
                )}
              </div>
              <ul className="space-y-1">
                {dryResult.edges.map((e) => (
                  <li
                    key={e.edge_id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded bg-surface px-2.5 py-1 text-[11px]"
                  >
                    <span className="font-mono text-ink-soft">
                      {e.source} → {e.target} ({e.condition_kind})
                    </span>
                    <div className="flex items-center gap-1.5">
                      <span className="text-ink-muted">{e.reason}</span>
                      <Badge tone={e.matched ? 'emerald' : 'slate'}>
                        {e.matched ? '命中' : '跳过'}
                      </Badge>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>
    </Modal>
  )
}
