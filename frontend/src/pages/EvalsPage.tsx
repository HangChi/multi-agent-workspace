/**
 * Agent 评测与回归对比工作台（045）：/settings/evals
 * 支持评测数据集管理、用例与确定性断言管理、批量评测实验（含 Prompt/Model 覆盖与 LLM 裁判）以及多实验横向对比。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import { fetchAgents, fetchGroups } from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import {
  addEvalCase,
  compareEvalExperiments,
  createEvalDataset,
  deleteEvalCase,
  deleteEvalDataset,
  fetchEvalCases,
  fetchEvalDatasets,
  fetchEvalExperiments,
  runEvalExperiment,
  type AssertionKind,
  type EvalAssertion,
  type EvalCompareResult,
} from '../api/evals'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select, Textarea } from '../components/ui/Field'
import { Modal } from '../components/ui/Modal'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { CardSkeleton } from '../components/ui/Skeleton'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'

const ASSERTION_OPTIONS: { value: AssertionKind; label: string }[] = [
  { value: 'contains', label: '包含关键词 (contains)' },
  { value: 'not_contains', label: '不包含关键词 (not_contains)' },
  { value: 'regex', label: '正则匹配 (regex)' },
  { value: 'json_schema', label: 'JSON 结构校验 (json_schema)' },
  { value: 'max_cost_cents', label: '成本上限分 (max_cost_cents)' },
  { value: 'max_duration_ms', label: '耗时上限 ms (max_duration_ms)' },
]

export function EvalsPage() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()

  const [error, setError] = useState<string | null>(null)
  const [selectedDatasetId, setSelectedDatasetId] = useState<string | null>(null)
  const [openCreateDs, setOpenCreateDs] = useState(false)
  const [openAddCase, setOpenAddCase] = useState(false)
  const [openRunExp, setOpenRunExp] = useState(false)

  // 数据集表单
  const [dsName, setDsName] = useState('')
  const [dsDesc, setDsDesc] = useState('')

  // 用例表单
  const [caseTitle, setCaseTitle] = useState('')
  const [casePrompt, setCasePrompt] = useState('')
  const [caseExpected, setCaseExpected] = useState('')
  const [assertionKind, setAssertionKind] = useState<AssertionKind>('contains')
  const [assertionVal, setAssertionVal] = useState('')

  // 实验表单
  const [expName, setExpName] = useState('')
  const [targetType, setTargetType] = useState<'agent' | 'group'>('agent')
  const [targetId, setTargetId] = useState('')
  const [promptOverride, setPromptOverride] = useState('')
  const [modelOverride, setModelOverride] = useState('')
  const [useJudge, setUseJudge] = useState(false)
  const [judgeRubric, setJudgeRubric] = useState('')

  // 对比勾选
  const [compareIds, setCompareIds] = useState<string[]>([])
  const [compareResult, setCompareResult] = useState<EvalCompareResult | null>(null)

  const { data: datasets = [], isLoading: loadingDs } = useQuery({
    queryKey: ['evalDatasets'],
    queryFn: fetchEvalDatasets,
  })
  const activeDatasetId = selectedDatasetId ?? datasets[0]?.id ?? null

  const { data: cases = [] } = useQuery({
    queryKey: ['evalCases', activeDatasetId],
    queryFn: () => fetchEvalCases(activeDatasetId!),
    enabled: Boolean(activeDatasetId),
  })

  const { data: experiments = [] } = useQuery({
    queryKey: ['evalExperiments', activeDatasetId],
    queryFn: () => fetchEvalExperiments(activeDatasetId ?? undefined),
    enabled: Boolean(activeDatasetId),
  })

  const { data: agentsData } = useQuery({
    queryKey: dictKeys.activeAgents,
    queryFn: () => fetchAgents({ status: 'active', all: true }),
  })
  const { data: groupsData } = useQuery({
    queryKey: dictKeys.allGroups,
    queryFn: () => fetchGroups({ all: true }),
  })

  const agents = (agentsData?.items ?? []).map((a) => ({ id: a.id, name: a.name }))
  const groups = (groupsData?.items ?? [])
    .filter((g) => g.status === 'active')
    .map((g) => ({ id: g.id, name: g.name }))
  const currentTargets = targetType === 'agent' ? agents : groups
  const effectiveTargetId = targetId || currentTargets[0]?.id || ''

  const createDsMut = useMutation({
    mutationFn: () =>
      createEvalDataset({ name: dsName.trim(), description: dsDesc.trim() || null }),
    onSuccess: (created) => {
      setOpenCreateDs(false)
      setDsName('')
      setDsDesc('')
      setSelectedDatasetId(created.id)
      void qc.invalidateQueries({ queryKey: ['evalDatasets'] })
      toast.success('已创建评测数据集')
    },
    onError: (e) => setError(extractError(e)),
  })

  const deleteDsMut = useMutation({
    mutationFn: (id: string) => deleteEvalDataset(id),
    onSuccess: () => {
      setSelectedDatasetId(null)
      setCompareIds([])
      setCompareResult(null)
      void qc.invalidateQueries({ queryKey: ['evalDatasets'] })
      toast.success('已删除评测数据集')
    },
    onError: (e) => setError(extractError(e)),
  })

  const addCaseMut = useMutation({
    mutationFn: async () => {
      const assertions: EvalAssertion[] = []
      if (assertionVal.trim()) {
        let parsedVal: unknown = assertionVal.trim()
        if (assertionKind === 'json_schema') {
          try {
            const obj = JSON.parse(assertionVal.trim())
            if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
              throw new Error('JSON Schema 断言值必须是合法 JSON 对象')
            }
            parsedVal = obj
          } catch (err) {
            throw new Error(
              err instanceof Error && err.message.includes('JSON Schema')
                ? err.message
                : 'JSON Schema 格式非法，请输入合法的 JSON 对象'
            )
          }
        } else if (assertionKind === 'max_cost_cents' || assertionKind === 'max_duration_ms') {
          const num = Number(assertionVal.trim())
          if (!Number.isFinite(num) || num < 0) {
            throw new Error('成本/耗时上限必须为非负数字')
          }
          parsedVal = Math.round(num)
        }
        assertions.push({ kind: assertionKind, value: parsedVal })
      }
      return addEvalCase(activeDatasetId!, {
        title: caseTitle.trim(),
        input_prompt: casePrompt.trim(),
        expected_output: caseExpected.trim() || null,
        assertions,
      })
    },
    onSuccess: () => {
      setOpenAddCase(false)
      setCaseTitle('')
      setCasePrompt('')
      setCaseExpected('')
      setAssertionVal('')
      void qc.invalidateQueries({ queryKey: ['evalCases', activeDatasetId] })
      void qc.invalidateQueries({ queryKey: ['evalDatasets'] })
      toast.success('已添加评测用例')
    },
    onError: (e) => setError(extractError(e)),
  })

  const deleteCaseMut = useMutation({
    mutationFn: (caseId: string) => deleteEvalCase(activeDatasetId!, caseId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['evalCases', activeDatasetId] })
      void qc.invalidateQueries({ queryKey: ['evalDatasets'] })
    },
    onError: (e) => setError(extractError(e)),
  })

  const runExpMut = useMutation({
    mutationFn: () =>
      runEvalExperiment({
        dataset_id: activeDatasetId!,
        name: expName.trim(),
        target_type: targetType,
        target_id: effectiveTargetId,
        prompt_override: promptOverride.trim() || null,
        model_override: modelOverride.trim() || null,
        use_llm_judge: useJudge,
        judge_rubric: judgeRubric.trim() || null,
      }),
    onSuccess: () => {
      setOpenRunExp(false)
      setExpName('')
      setPromptOverride('')
      setModelOverride('')
      void qc.invalidateQueries({ queryKey: ['evalExperiments', activeDatasetId] })
      void qc.invalidateQueries({ queryKey: ['evalDatasets'] })
      toast.success('评测实验已完成')
    },
    onError: (e) => setError(extractError(e)),
  })

  const compareMut = useMutation({
    mutationFn: () => compareEvalExperiments(compareIds),
    onSuccess: (res) => setCompareResult(res),
    onError: (e) => setError(extractError(e)),
  })

  const toggleCompare = (id: string) => {
    setCompareIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  return (
    <Page>
      <PageHeader
        title={t('page.evals.title')}
        description={t('page.evals.desc')}
        actions={
          <Button variant="primary" size="sm" leftIcon="plus" onClick={() => setOpenCreateDs(true)}>
            新建数据集
          </Button>
        }
      />

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mb-4" />}

      {loadingDs ? (
        <CardSkeleton lines={3} />
      ) : datasets.length === 0 ? (
        <EmptyState
          icon="sparkles"
          title="尚未创建评测数据集"
          description="创建数据集并沉淀核心业务用例后，每次修改提示词或切换模型都可以一键量化验证效果。"
          action={
            <Button variant="primary" size="sm" onClick={() => setOpenCreateDs(true)}>
              创建首个数据集
            </Button>
          }
        />
      ) : (
        <div className="grid gap-5 lg:grid-cols-[260px_minmax(0,1fr)]">
          {/* 左侧数据集列表 */}
          <aside className="space-y-2">
            {datasets.map((ds) => {
              const active = ds.id === activeDatasetId
              return (
                <Card
                  key={ds.id}
                  className={`p-3 transition-colors ${
                    active ? 'border-brand-500 ring-1 ring-brand-500/30' : 'hover:bg-surface-subtle'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <button
                      type="button"
                      className="min-w-0 flex-1 text-left"
                      onClick={() => {
                        setSelectedDatasetId(ds.id)
                        setCompareIds([])
                        setCompareResult(null)
                      }}
                    >
                      <p className="truncate text-sm font-semibold text-ink">{ds.name}</p>
                      <p className="mt-0.5 text-xs text-ink-faint">
                        {ds.case_count} 用例 · {ds.experiment_count} 实验
                      </p>
                    </button>
                    <Button
                      variant="ghost"
                      size="xs"
                      onClick={async () => {
                        const ok = await confirm({
                          title: '删除评测数据集',
                          description: `删除「${ds.name}」会一并清理其下用例与实验记录。`,
                          confirmText: '确认删除',
                          tone: 'danger',
                        })
                        if (ok) deleteDsMut.mutate(ds.id)
                      }}
                    >
                      删除
                    </Button>
                  </div>
                </Card>
              )
            })}
          </aside>

          {/* 右侧：用例与实验对比 */}
          <div className="space-y-6">
            {/* 用例区块 */}
            <section className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-base font-semibold text-ink">回归测试用例 ({cases.length})</h2>
                <div className="flex gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    leftIcon="plus"
                    onClick={() => setOpenAddCase(true)}
                  >
                    添加用例
                  </Button>
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={cases.length === 0}
                    onClick={() => setOpenRunExp(true)}
                  >
                    发起批量评测
                  </Button>
                </div>
              </div>

              {cases.length === 0 ? (
                <Card className="p-4 text-xs text-ink-muted">
                  暂无用例。点击「添加用例」手动录入，或在任意 Run 详情页点击「沉淀为评测用例」。
                </Card>
              ) : (
                <div className="space-y-2">
                  {cases.map((c) => (
                    <Card key={c.id} className="p-3">
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-medium text-ink">{c.title}</span>
                            {c.assertions_json.map((a, idx) => (
                              <Badge key={idx} tone="brand">
                                {a.kind}
                              </Badge>
                            ))}
                          </div>
                          <p className="line-clamp-2 text-xs text-ink-muted">{c.input_prompt}</p>
                        </div>
                        <Button
                          variant="ghost"
                          size="xs"
                          onClick={() => deleteCaseMut.mutate(c.id)}
                        >
                          移除
                        </Button>
                      </div>
                    </Card>
                  ))}
                </div>
              )}
            </section>

            {/* 实验记录与对比区块 */}
            <section className="space-y-3 border-t border-line pt-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-base font-semibold text-ink">
                  评测实验历史 ({experiments.length})
                </h2>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={compareIds.length < 2}
                  loading={compareMut.isPending}
                  onClick={() => compareMut.mutate()}
                >
                  横向对比已选 ({compareIds.length})
                </Button>
              </div>

              {experiments.length === 0 ? (
                <Card className="p-4 text-xs text-ink-muted">尚未执行评测实验。</Card>
              ) : (
                <div className="space-y-2">
                  {experiments.map((exp) => {
                    const s = exp.summary_json
                    return (
                      <Card key={exp.id} className="p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <label className="flex cursor-pointer items-center gap-2">
                            <input
                              type="checkbox"
                              checked={compareIds.includes(exp.id)}
                              onChange={() => toggleCompare(exp.id)}
                            />
                            <span className="font-semibold text-ink">{exp.name}</span>
                            {exp.model_override && (
                              <Badge tone="sky">模型：{exp.model_override}</Badge>
                            )}
                            {exp.use_llm_judge && <Badge tone="brand">LLM Judge</Badge>}
                          </label>
                          {s && (
                            <div className="flex flex-wrap items-center gap-2 text-xs">
                              <Badge tone={s.pass_rate >= 0.8 ? 'emerald' : 'amber'}>
                                通过率 {(s.pass_rate * 100).toFixed(0)}%
                              </Badge>
                              <Badge tone="brand">均分 {s.avg_score}</Badge>
                              <Badge tone="slate">均耗 {s.avg_duration_ms}ms</Badge>
                              <Badge tone="slate">成本 {s.total_cost_cents}分</Badge>
                            </div>
                          )}
                        </div>
                      </Card>
                    )
                  })}
                </div>
              )}

              {compareResult && (
                <Card className="space-y-3 p-4">
                  <h3 className="text-sm font-semibold text-ink">A/B 实验横向对比矩阵</h3>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-line text-ink-muted">
                          <th className="py-2 pr-3">用例</th>
                          {compareResult.experiments.map((item) => (
                            <th key={item.experiment.id} className="px-3 py-2">
                              {item.experiment.name}（{(item.pass_rate * 100).toFixed(0)}% /{' '}
                              {item.avg_score}分）
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line-subtle">
                        {compareResult.case_matrix.map((row) => (
                          <tr key={row.case_id}>
                            <td className="py-2 pr-3 font-medium text-ink">{row.case_title}</td>
                            {compareResult.experiments.map((item) => {
                              const cell = row.scores[item.experiment.id]
                              return (
                                <td key={item.experiment.id} className="px-3 py-2 font-mono">
                                  {cell ? (
                                    <Badge tone={cell.passed ? 'emerald' : 'rose'}>
                                      {cell.passed ? 'PASS' : 'FAIL'} · {cell.overall_score}
                                    </Badge>
                                  ) : (
                                    '-'
                                  )}
                                </td>
                              )
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Card>
              )}
            </section>
          </div>
        </div>
      )}

      {/* 新建数据集弹窗 */}
      <Modal
        open={openCreateDs}
        onClose={() => setOpenCreateDs(false)}
        title="新建评测数据集"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenCreateDs(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createDsMut.isPending}
              disabled={!dsName.trim()}
              onClick={() => createDsMut.mutate()}
            >
              创建
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <Input
            label="数据集名称"
            required
            placeholder="例如：代码审查回归集 v1"
            value={dsName}
            onChange={(e) => setDsName(e.target.value)}
          />
          <Textarea
            label="说明（可选）"
            rows={2}
            value={dsDesc}
            onChange={(e) => setDsDesc(e.target.value)}
          />
        </div>
      </Modal>

      {/* 添加用例弹窗 */}
      <Modal
        open={openAddCase}
        onClose={() => setOpenAddCase(false)}
        title="添加回归测试用例"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenAddCase(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={addCaseMut.isPending}
              disabled={!caseTitle.trim() || !casePrompt.trim()}
              onClick={() => addCaseMut.mutate()}
            >
              保存用例
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <Input
            label="用例标题"
            required
            value={caseTitle}
            onChange={(e) => setCaseTitle(e.target.value)}
          />
          <Textarea
            label="测试输入 Prompt"
            required
            rows={3}
            value={casePrompt}
            onChange={(e) => setCasePrompt(e.target.value)}
          />
          <Textarea
            label="参考期望输出（可选，供 LLM Judge 参考）"
            rows={2}
            value={caseExpected}
            onChange={(e) => setCaseExpected(e.target.value)}
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="确定性断言类型（可选）"
              value={assertionKind}
              onChange={(e) => setAssertionKind(e.target.value as AssertionKind)}
            >
              {ASSERTION_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </Select>
            <Input
              label="断言期望值（留空不加断言）"
              placeholder="如关键词、正则或 JSON Schema"
              value={assertionVal}
              onChange={(e) => setAssertionVal(e.target.value)}
            />
          </div>
        </div>
      </Modal>

      {/* 发起批量评测实验弹窗 */}
      <Modal
        open={openRunExp}
        onClose={() => setOpenRunExp(false)}
        title="发起批量评测实验"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenRunExp(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={runExpMut.isPending}
              disabled={!expName.trim() || !effectiveTargetId}
              onClick={() => runExpMut.mutate()}
            >
              立即评测
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <Input
            label="实验名称"
            required
            placeholder="例如：gpt-4o-mini + 新版精简提示词"
            value={expName}
            onChange={(e) => setExpName(e.target.value)}
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="评测对象类型"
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
              label="目标 Agent / 组"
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
          <Input
            label="模型覆盖（可选，用于多模型 A/B 对比）"
            placeholder="例如：claude-3-5-sonnet / deepseek-chat"
            value={modelOverride}
            onChange={(e) => setModelOverride(e.target.value)}
          />
          <Textarea
            label="系统提示词覆盖（可选，用于 Prompt A/B 对比）"
            rows={3}
            value={promptOverride}
            onChange={(e) => setPromptOverride(e.target.value)}
          />
          <label className="flex items-center gap-2 text-xs text-ink-soft">
            <input
              type="checkbox"
              checked={useJudge}
              onChange={(e) => setUseJudge(e.target.checked)}
            />
            启用 LLM-as-a-Judge 综合语义裁判打分
          </label>
          {useJudge && (
            <Input
              label="裁判评分标准（Rubric，可选）"
              placeholder="例如：准确性 50%、结构清晰 30%、无幻觉 20%"
              value={judgeRubric}
              onChange={(e) => setJudgeRubric(e.target.value)}
            />
          )}
        </div>
      </Modal>
    </Page>
  )
}
