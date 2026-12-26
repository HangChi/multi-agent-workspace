/**
 * 项目排期甘特视图与两步预检式安全批量启动弹窗（039）。
 */

import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  batchStartRequests,
  fetchAgents,
  fetchGroups,
  fetchProjectSchedule,
} from '../../api/endpoints'
import type { BatchStartResult, Project } from '../../api/endpoints'
import { useAuth } from '../../hooks/useAuth'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { useToast } from '../ui/useToast'

interface Props {
  project: Project
  onClose: () => void
}

function formatShortTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mi = String(d.getMinutes()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}`
}

export function ProjectScheduleModal({ project, onClose }: Props) {
  const qc = useQueryClient()
  const toast = useToast()
  const { user } = useAuth()
  const isViewer = user?.role === 'viewer'

  const [selectedIdsOverride, setSelectedIdsOverride] = useState<string[] | null>(null)
  const [targetValue, setTargetValue] = useState('')
  const [strictBudget, setStrictBudget] = useState(true)
  const [preview, setPreview] = useState<BatchStartResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  const { data: schedule, isLoading } = useQuery({
    queryKey: ['projectSchedule', project.id],
    queryFn: () => fetchProjectSchedule(project.id),
  })

  const { data: agentsData } = useQuery({
    queryKey: ['agents', 'active', 'all'],
    queryFn: () => fetchAgents({ status: 'active', all: true }),
    enabled: !isViewer,
  })
  const { data: groupsData } = useQuery({
    queryKey: ['groups', 'all'],
    queryFn: () => fetchGroups({ all: true }),
    enabled: !isViewer,
  })

  const agents = useMemo(() => agentsData?.items ?? [], [agentsData?.items])
  const groups = useMemo(
    () => (groupsData?.items ?? []).filter((g) => g.status === 'active'),
    [groupsData?.items]
  )

  const selectedIds = useMemo(
    () => selectedIdsOverride ?? (schedule ? schedule.bars.map((b) => b.id) : []),
    [selectedIdsOverride, schedule]
  )

  const effectiveTargetValue = useMemo(() => {
    if (targetValue) return targetValue
    if (agents.length > 0) return `agent:${agents[0].id}`
    if (groups.length > 0) return `group:${groups[0].id}`
    return ''
  }, [agents, groups, targetValue])

  const parsedTarget = useMemo(() => {
    if (!effectiveTargetValue.includes(':')) return null
    const [type, id] = effectiveTargetValue.split(':', 2)
    if ((type === 'agent' || type === 'group') && id) {
      return { assignee_type: type as 'agent' | 'group', assignee_id: id }
    }
    return null
  }, [effectiveTargetValue])

  const previewMut = useMutation({
    mutationFn: async () => {
      if (!parsedTarget) throw new Error('请先选择目标 Agent 或组')
      return batchStartRequests({
        request_ids: selectedIds,
        assignee_type: parsedTarget.assignee_type,
        assignee_id: parsedTarget.assignee_id,
        dry_run: true,
        strict_budget: strictBudget,
      })
    },
    onSuccess: (res) => {
      setError(null)
      setPreview(res)
    },
    onError: (err) => setError(extractError(err)),
  })

  const launchMut = useMutation({
    mutationFn: async () => {
      if (!parsedTarget) throw new Error('请先选择目标 Agent 或组')
      return batchStartRequests({
        request_ids: selectedIds,
        assignee_type: parsedTarget.assignee_type,
        assignee_id: parsedTarget.assignee_id,
        dry_run: false,
        strict_budget: strictBudget,
      })
    },
    onSuccess: (res) => {
      setError(null)
      setPreview(null)
      toast.success(`已安全批量启动 ${res.started_count} 条就绪需求`)
      void qc.invalidateQueries({ queryKey: ['projectSchedule', project.id] })
      void qc.invalidateQueries({ queryKey: ['requests'] })
      void qc.invalidateQueries({ queryKey: ['runs'] })
    },
    onError: (err) => setError(extractError(err)),
  })

  const timelineRange = useMemo(() => {
    if (!schedule || schedule.bars.length === 0) return { minMs: 0, spanMs: 1 }
    const minMs = new Date(schedule.timeline_start_at).getTime()
    const maxMs = new Date(schedule.timeline_end_at).getTime()
    return { minMs, spanMs: Math.max(1, maxMs - minMs) }
  }, [schedule])

  const toggleId = (id: string) => {
    setPreview(null)
    setSelectedIdsOverride((prev) => {
      const base = prev ?? (schedule ? schedule.bars.map((b) => b.id) : [])
      return base.includes(id) ? base.filter((x) => x !== id) : [...base, id]
    })
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`排期甘特与批量启动 · ${project.name}`}
      description="按前置依赖拓扑自动推算起止时间线与工时加权关键路径；批量启动前自动预检阻塞项与月度配额余量。"
      size="lg"
      footer={
        <Button variant="secondary" onClick={onClose}>
          关闭
        </Button>
      }
    >
      <div className="space-y-4">
        {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

        {isLoading || !schedule ? (
          <p className="py-6 text-center text-sm text-ink-faint">正在计算排期时间轴…</p>
        ) : schedule.bars.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line px-4 py-8 text-center text-sm text-ink-faint">
            该项目下暂无需求，归类需求并设置预计工时后即可查看甘特排期。
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface-muted/60 px-3 py-2 text-xs">
              <Badge tone="slate">共 {schedule.total_requests} 条需求</Badge>
              <Badge tone="sky">累计估算 {schedule.total_estimated_hours}h</Badge>
              <Badge tone="amber">关键路径 {schedule.critical_path_hours}h</Badge>
              <Badge tone="emerald">就绪 {schedule.ready_request_ids.length} 条</Badge>
              {schedule.blocked_request_ids.length > 0 && (
                <Badge tone="rose">依赖阻塞 {schedule.blocked_request_ids.length} 条</Badge>
              )}
              <span className="ml-auto font-mono text-[11px] text-ink-faint">
                {formatShortTime(schedule.timeline_start_at)} →{' '}
                {formatShortTime(schedule.timeline_end_at)}
              </span>
            </div>

            <div className="max-h-72 space-y-2 overflow-y-auto pr-1">
              {schedule.bars.map((bar) => {
                const startMs = new Date(bar.computed_start_at).getTime()
                const endMs = new Date(bar.computed_end_at).getTime()
                const leftPct = Math.max(
                  0,
                  Math.min(92, ((startMs - timelineRange.minMs) / timelineRange.spanMs) * 100)
                )
                const widthPct = Math.max(
                  8,
                  Math.min(100 - leftPct, ((endMs - startMs) / timelineRange.spanMs) * 100)
                )
                const checked = selectedIds.includes(bar.id)

                return (
                  <div
                    key={bar.id}
                    className="rounded-lg border border-line bg-surface px-3 py-2 text-xs"
                  >
                    <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                      <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                        {!isViewer && (
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleId(bar.id)}
                            aria-label={`选择需求 ${bar.title}`}
                          />
                        )}
                        <span className="truncate font-medium text-ink">{bar.title}</span>
                        {bar.is_critical && <Badge tone="amber">关键路径</Badge>}
                        {bar.blocked ? (
                          <Badge tone="rose">前置未完成 ({bar.unmet_count})</Badge>
                        ) : bar.ready_to_start ? (
                          <Badge tone="emerald">可启动</Badge>
                        ) : (
                          <Badge tone="slate">{bar.status}</Badge>
                        )}
                      </label>
                      <span className="shrink-0 font-mono text-[11px] text-ink-faint">
                        {bar.effective_hours}h · {formatShortTime(bar.computed_start_at)} ~{' '}
                        {formatShortTime(bar.computed_end_at)}
                      </span>
                    </div>

                    <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-surface-muted">
                      <div
                        style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                        className={
                          bar.is_critical
                            ? 'absolute inset-y-0 rounded-full bg-amber-500'
                            : bar.blocked
                              ? 'absolute inset-y-0 rounded-full bg-slate-400'
                              : 'absolute inset-y-0 rounded-full bg-brand-600'
                        }
                      />
                    </div>
                  </div>
                )
              })}
            </div>

            {!isViewer && (
              <div className="space-y-3 rounded-xl border border-line bg-surface-muted/50 p-3">
                <div className="flex flex-wrap items-end gap-3">
                  <Select
                    label="批量分配执行目标"
                    value={effectiveTargetValue}
                    onChange={(e) => {
                      setTargetValue(e.target.value)
                      setPreview(null)
                    }}
                    controlSize="sm"
                    wrapperClassName="min-w-[14rem] flex-1"
                  >
                    {agents.length === 0 && groups.length === 0 && (
                      <option value="">暂无可用 Agent 或组</option>
                    )}
                    {agents.map((a) => (
                      <option key={`agent:${a.id}`} value={`agent:${a.id}`}>
                        Agent · {a.name}
                      </option>
                    ))}
                    {groups.map((g) => (
                      <option key={`group:${g.id}`} value={`group:${g.id}`}>
                        组 · {g.name}
                      </option>
                    ))}
                  </Select>

                  <label className="inline-flex h-8 cursor-pointer items-center gap-1.5 text-xs text-ink-soft">
                    <input
                      type="checkbox"
                      checked={strictBudget}
                      onChange={(e) => {
                        setStrictBudget(e.target.checked)
                        setPreview(null)
                      }}
                    />
                    <span>严格预算余量保护</span>
                  </label>

                  <Button
                    size="sm"
                    variant="secondary"
                    loading={previewMut.isPending}
                    disabled={selectedIds.length === 0 || !parsedTarget}
                    onClick={() => previewMut.mutate()}
                  >
                    预检批量启动
                  </Button>
                </div>

                {preview && (
                  <div className="space-y-2 rounded-lg border border-line bg-surface p-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="font-medium text-ink">
                        预检结果：可启动 {preview.ready_count} 条 · 自动跳过 {preview.skipped_count}{' '}
                        条
                      </p>
                      <span className="font-mono text-ink-muted">
                        预估上限 ¥{(preview.estimated_total_cost_cap_cents / 100).toFixed(2)} /
                        可用余额 ¥{(preview.available_budget_cents / 100).toFixed(2)}
                      </span>
                    </div>

                    {!preview.within_budget && (
                      <p className="rounded bg-rose-50 px-2 py-1 text-rose-700">
                        预估总费用上限超出当前可用配额余额，开启严格预算保护时将拦截入队。
                      </p>
                    )}

                    {preview.skipped_items.length > 0 && (
                      <ul className="space-y-1 text-ink-muted">
                        {preview.skipped_items.map((sk) => (
                          <li key={sk.request_id}>
                            跳过「{sk.title ?? sk.request_id}」：{sk.detail}
                          </li>
                        ))}
                      </ul>
                    )}

                    <div className="flex justify-end pt-1">
                      <Button
                        size="sm"
                        variant="primary"
                        loading={launchMut.isPending}
                        disabled={
                          preview.ready_count === 0 || (strictBudget && !preview.within_budget)
                        }
                        onClick={() => launchMut.mutate()}
                      >
                        确认批量启动（{preview.ready_count} 条）
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </Modal>
  )
}
