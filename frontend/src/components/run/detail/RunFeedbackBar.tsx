/**
 * Run 结果人工标注栏（045）：👍/👎 反馈 + 纠偏期望输出 + 一键沉淀至评测数据集。
 */

import { useEffect, useState } from 'react'

import { extractError } from '../../../api/client'
import {
  addEvalCaseFromRun,
  fetchEvalDatasets,
  fetchRunFeedback,
  upsertRunFeedback,
  type EvalDataset,
  type RunFeedback,
} from '../../../api/evals'
import { Button } from '../../ui/Button'
import { Input, Select, Textarea } from '../../ui/Field'
import { Modal } from '../../ui/Modal'
import { useToast } from '../../ui/useToast'

export function RunFeedbackBar({ runId }: { runId: string }) {
  const toast = useToast()
  const [feedback, setFeedback] = useState<RunFeedback | null>(null)
  const [expanded, setExpanded] = useState(false)
  const [comment, setComment] = useState('')
  const [correction, setCorrection] = useState('')
  const [saving, setSaving] = useState(false)

  const [openDatasetModal, setOpenDatasetModal] = useState(false)
  const [datasets, setDatasets] = useState<EvalDataset[]>([])
  const [selectedDatasetId, setSelectedDatasetId] = useState('')
  const [savingCase, setSavingCase] = useState(false)

  useEffect(() => {
    let active = true
    void fetchRunFeedback(runId)
      .then((res) => {
        if (!active || !res) return
        setFeedback(res)
        setComment(res.comment ?? '')
        setCorrection(res.correction ?? '')
      })
      .catch(() => {
        /* 单测未 mock 时静默 */
      })
    return () => {
      active = false
    }
  }, [runId])

  const submitRating = async (rating: 1 | -1) => {
    setSaving(true)
    try {
      const saved = await upsertRunFeedback(runId, {
        rating,
        comment: comment.trim() || null,
        correction: correction.trim() || null,
      })
      setFeedback(saved)
      if (rating === -1) setExpanded(true)
      toast.success(rating === 1 ? '已记录正向标注 👍' : '已记录负向标注 👎，可补充纠偏建议')
    } catch (e) {
      toast.error('保存标注失败', extractError(e))
    } finally {
      setSaving(false)
    }
  }

  const openSaveToDataset = async () => {
    setOpenDatasetModal(true)
    try {
      const list = await fetchEvalDatasets()
      setDatasets(list)
      if (list[0]) setSelectedDatasetId(list[0].id)
    } catch (e) {
      toast.error('加载评测数据集失败', extractError(e))
    }
  }

  const confirmSaveToDataset = async () => {
    if (!selectedDatasetId) return
    setSavingCase(true)
    try {
      await addEvalCaseFromRun(selectedDatasetId, runId, {
        expected_output: correction.trim() || undefined,
      })
      setOpenDatasetModal(false)
      toast.success('已一键沉淀为评测用例')
    } catch (e) {
      toast.error('沉淀用例失败', extractError(e))
    } finally {
      setSavingCase(false)
    }
  }

  return (
    <div className="rounded-lg border border-line-subtle bg-surface-muted/40 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs text-ink-muted">
          <span className="font-medium text-ink-soft">结果质量标注</span>
          <Button
            variant={feedback?.rating === 1 ? 'primary' : 'secondary'}
            size="xs"
            disabled={saving}
            onClick={() => void submitRating(1)}
          >
            👍 满意
          </Button>
          <Button
            variant={feedback?.rating === -1 ? 'danger' : 'secondary'}
            size="xs"
            disabled={saving}
            onClick={() => void submitRating(-1)}
          >
            👎 待改进
          </Button>
          <Button variant="ghost" size="xs" onClick={() => setExpanded((v) => !v)}>
            {expanded ? '收起纠偏' : '补充纠偏'}
          </Button>
        </div>

        <Button variant="secondary" size="xs" onClick={() => void openSaveToDataset()}>
          沉淀为评测用例
        </Button>
      </div>

      {expanded && (
        <div className="mt-3 space-y-2 border-t border-line-subtle pt-3">
          <Input
            label="备注说明"
            placeholder="例如：结论准确但格式缺少表格 / 遗漏了边界条件"
            value={comment}
            onChange={(e) => setComment(e.target.value)}
          />
          <Textarea
            label="期望输出 / 纠偏参考（沉淀用例时将自动作为参考答案）"
            rows={2}
            value={correction}
            onChange={(e) => setCorrection(e.target.value)}
          />
          <div className="flex justify-end">
            <Button
              variant="primary"
              size="xs"
              loading={saving}
              onClick={() => void submitRating(feedback?.rating === 1 ? 1 : -1)}
            >
              保存纠偏反馈
            </Button>
          </div>
        </div>
      )}

      <Modal
        open={openDatasetModal}
        onClose={() => setOpenDatasetModal(false)}
        title="沉淀为评测用例"
        description="把当前 Run 的任务输入与产出/纠偏参考加入回归数据集，供后续 Prompt 或模型改动对比。"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenDatasetModal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={savingCase}
              disabled={!selectedDatasetId}
              onClick={() => void confirmSaveToDataset()}
            >
              确认加入数据集
            </Button>
          </div>
        }
      >
        {datasets.length === 0 ? (
          <p className="text-xs text-ink-muted">
            暂无评测数据集，请先前往「设置 → 评测调优」创建数据集。
          </p>
        ) : (
          <Select
            label="目标评测数据集"
            value={selectedDatasetId}
            onChange={(e) => setSelectedDatasetId(e.target.value)}
          >
            {datasets.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}（{d.case_count} 条用例）
              </option>
            ))}
          </Select>
        )}
      </Modal>
    </div>
  )
}
