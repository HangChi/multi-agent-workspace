/**
 * Agent / 模板共用的配置字段区（T030 起）。
 *
 * 为什么抽这一层：AgentForm 与 TemplateForm 曾各自抄了 170 行逐字重复的
 * 配置表单（MODELS、工具目录 effect、运行参数 fieldset、工具白名单 chips），
 * 两套校验与默认值必然漂移。模板与 Agent 的配置字段本就逐字同义
 * （模板即配置快照），差异只在三处，全部通过 props 表达：
 * - nameLabel / nameHint：标题文案（Agent「名称」vs 模板「模板名称」+ 撞名提示）
 * - egressHint：出网模式说明（模板版要指向「具体 Agent 上配置」）
 * - toolsFootnote：工具区脚注（模板版说明下线自动过滤）
 *
 * 不含：出站规则 / 外部工具授权（挂在具体 Agent 上，模板实例化后才谈得上）、
 * 提交栏（两个表单的按钮文案与粘性行为不同）。
 */

import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'

import { fetchAvailableModels } from '../../api/endpoints'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Icon } from '../ui/Icons'
import { Input, NumberInput, Slider, Select, Textarea } from '../ui/Field'
import { Skeleton } from '../ui/Skeleton'
import { cn } from '../ui/cn'
import { hasFinePointer } from '../../utils/platform'
import { BYOA_RUNTIME_OPTIONS, MODELS, type AgentConfigValues } from './constants'
import type { AgentRuntimeType } from '../../api/agents'
import { useToolsCatalog } from '../../hooks/useToolsCatalog'

interface Props {
  idPrefix: string
  values: AgentConfigValues
  set: <K extends keyof AgentConfigValues>(key: K, value: AgentConfigValues[K]) => void
  /** 是否已点击提交触发全量校验 */
  touched: boolean
  /** 按字段记录失焦状态，避免刚离开第一个输入框就把未触碰的必填项全部标红 */
  touchedFields?: Partial<Record<'name' | 'system_prompt', boolean>>
  onBlurField?: (field: 'name' | 'system_prompt') => void
  /** 服务端字段级错误（409 撞名等）钉到具体字段 */
  error?: string | null
  errorField?: 'name' | 'system_prompt' | null
  nameLabel: string
  nameHint?: string
  namePlaceholder: string
  egressHint?: string
  toolsFootnote?: ReactNode
  /** 033 / P0：展示「需人工审批」工具选择 */
  showApproval?: boolean
  /** P2：展示模板参数化变量定义（variables_schema，仅模板表单） */
  showVariablesSchema?: boolean
  /** P2：从模板实例化时渲染 {{var}} 表单输入框 */
  templateVariablesSchema?: Record<string, unknown> | null
  /** P2：向父表单同步 JSON Schema 解析错误，阻止无效 JSON 提交 */
  onSchemaErrorChange?: (hasError: boolean) => void
}

function extractPlaceholderKeys(text: string): string[] {
  const keys = new Set<string>()
  const re = /\{\{\s*([a-zA-Z0-9_]+)\s*\}\}/g
  let m: RegExpExecArray | null = re.exec(text)
  while (m) {
    keys.add(m[1])
    m = re.exec(text)
  }
  return Array.from(keys)
}

export function AgentConfigFields({
  idPrefix,
  values,
  set,
  touched,
  touchedFields,
  onBlurField,
  error,
  errorField,
  nameLabel,
  nameHint,
  namePlaceholder,
  egressHint,
  toolsFootnote,
  showApproval,
  showVariablesSchema,
  templateVariablesSchema,
  onSchemaErrorChange,
}: Props) {
  const [outputSchemaText, setOutputSchemaText] = useState(() =>
    values.output_schema ? JSON.stringify(values.output_schema, null, 2) : ''
  )
  const [outputSchemaErr, setOutputSchemaErr] = useState<string | null>(null)
  const [varsSchemaText, setVarsSchemaText] = useState(() =>
    values.variables_schema ? JSON.stringify(values.variables_schema, null, 2) : ''
  )
  const [varsSchemaErr, setVarsSchemaErr] = useState<string | null>(null)

  const syncJsonField = (
    raw: string,
    field: 'output_schema' | 'variables_schema',
    setText: (v: string) => void,
    setErr: (e: string | null) => void,
    otherErr: string | null
  ) => {
    setText(raw)
    const trimmed = raw.trim()
    if (!trimmed) {
      setErr(null)
      set(field, null)
      onSchemaErrorChange?.(Boolean(otherErr))
      return
    }
    try {
      const parsed: unknown = JSON.parse(trimmed)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setErr('必须是 JSON 对象（以 { 开头）')
        onSchemaErrorChange?.(true)
        return
      }
      setErr(null)
      set(field, parsed as Record<string, unknown>)
      onSchemaErrorChange?.(Boolean(otherErr))
    } catch {
      setErr('JSON 语法格式有误，请检查引号与逗号')
      onSchemaErrorChange?.(true)
    }
  }

  const variableKeys = (() => {
    const schemaKeys = templateVariablesSchema ? Object.keys(templateVariablesSchema) : []
    const promptKeys = templateVariablesSchema ? extractPlaceholderKeys(values.system_prompt) : []
    return Array.from(new Set([...schemaKeys, ...promptKeys]))
  })()
  const {
    catalog,
    isLoading: toolsLoading,
    isError: toolsError,
    refetch: refetchTools,
  } = useToolsCatalog()

  const { data: dynamicModels } = useQuery({
    queryKey: ['availableLlmModels'],
    queryFn: fetchAvailableModels,
    staleTime: 60_000,
    retry: false,
  })
  const mergedModels =
    dynamicModels && dynamicModels.length > 0
      ? Array.from(new Set([...dynamicModels.map((item) => item.model), ...MODELS]))
      : MODELS

  const toggleTool = (tool: string) => {
    const removing = values.tools.includes(tool)
    set('tools', removing ? values.tools.filter((t) => t !== tool) : [...values.tools, tool])
    // 取消工具时同步移除其审批标记，避免残留无意义的审批项
    if (removing && values.approval_tools?.includes(tool)) {
      set(
        'approval_tools',
        values.approval_tools.filter((t) => t !== tool)
      )
    }
  }

  const toggleApproval = (tool: string) => {
    const current = values.approval_tools ?? []
    set(
      'approval_tools',
      current.includes(tool) ? current.filter((t) => t !== tool) : [...current, tool]
    )
  }

  const nameTouched = touched || Boolean(touchedFields?.name)
  const promptTouched = touched || Boolean(touchedFields?.system_prompt)
  const nameError =
    (nameTouched && !values.name.trim() ? `请填写${nameLabel}` : null) ??
    (errorField === 'name' ? error : null)
  const promptError =
    (promptTouched && !values.system_prompt.trim() ? '请填写系统提示词' : null) ??
    (errorField === 'system_prompt' ? error : null)

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Input
          id={`${idPrefix}-name`}
          label={nameLabel}
          required
          value={values.name}
          onChange={(e) => set('name', e.target.value)}
          onBlur={() => onBlurField?.('name')}
          error={nameError}
          hint={nameHint}
          placeholder={namePlaceholder}
          maxLength={60}
          // 打开表单即聚焦名称（精确指针设备）：触屏不 autofocus，
          // 一进页面就弹键盘会把标题和 CTA 顶出首屏
          autoFocus={hasFinePointer()}
        />
        <Select
          label="模型"
          value={values.model}
          onChange={(e) => set('model', e.target.value)}
          hint="模型决定能力上限与成本单价"
        >
          {/*
            存量 Agent 的 model 可能是切换端点前的名字（如 gpt-4o-mini），
            它不在 MODELS 里时受控 select 会显示成空白。把当前值补到第一项，
            让用户至少看到「它现在是什么」，再决定要不要改。
          */}
          {(mergedModels.includes(values.model)
            ? mergedModels
            : [values.model, ...mergedModels]
          ).map((m) => (
            <option key={m} value={m}>
              {m}
              {mergedModels.includes(m) ? '' : '（不在预设列表）'}
            </option>
          ))}
        </Select>
      </div>

      <Input
        label="描述"
        value={values.description ?? ''}
        onChange={(e) => set('description', e.target.value)}
        placeholder="一句话说明这个 Agent 负责什么"
        maxLength={200}
      />

      <Textarea
        id={`${idPrefix}-prompt`}
        label="系统提示词"
        required
        value={values.system_prompt}
        onChange={(e) => set('system_prompt', e.target.value)}
        onBlur={() => onBlurField?.('system_prompt')}
        error={promptError}
        rows={6}
        showCount
        maxLength={8000}
        placeholder={
          '你是一个专业的代码审查助手。\n请从可读性、边界条件、安全隐患三个角度审查代码…'
        }
        hint="提示词里写清角色、输入输出格式与禁止事项，执行稳定性会明显提升"
        className="font-mono text-ui leading-relaxed"
      />

      <fieldset className="rounded-xl border border-line bg-surface-muted/60 p-4">
        <legend className="px-1.5 text-ui font-medium text-ink-soft">运行参数</legend>

        <Slider
          label="温度"
          value={values.temperature}
          onValueChange={(v) => set('temperature', v)}
          min={0}
          max={2}
          step={0.1}
          displayValue={values.temperature.toFixed(1)}
          hint="越低越稳定保守，越高越发散；结构化任务建议 0.2~0.5"
          wrapperClassName="mb-4"
        />

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <NumberInput
            label="最大步数"
            value={values.max_steps}
            onValueChange={(v) => set('max_steps', v)}
            min={1}
            max={100}
            suffix="步"
            hint="单次运行最多调用轮数"
          />
          <NumberInput
            label="超时"
            value={values.max_run_seconds}
            onValueChange={(v) => set('max_run_seconds', v)}
            min={10}
            max={3600}
            step={10}
            suffix="秒"
            hint="超时后任务标记为 timeout"
          />
          <NumberInput
            label="成本上限"
            value={values.cost_limit_cents}
            onValueChange={(v) => set('cost_limit_cents', v)}
            min={0}
            max={1000000}
            step={100}
            suffix="分"
            hint={`约 ¥${(values.cost_limit_cents / 100).toFixed(2)}，超出即中止`}
          />
        </div>
      </fieldset>

      <Select
        label="出网模式"
        value={values.egress_mode}
        onChange={(e) => set('egress_mode', e.target.value as 'default' | 'restricted')}
        hint={
          egressHint ??
          (values.egress_mode === 'default'
            ? '默认允许访问公网，同时拦截内网和云元数据地址。'
            : '仅允许下方已配置的 Agent 出站域名清单；内置黑名单始终生效。')
        }
      >
        <option value="default">默认放行（内网黑名单强制拦截）</option>
        <option value="restricted">限制模式（按 Agent 域名白名单放行）</option>
      </Select>

      {showApproval && (
        <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-line bg-surface-muted/50 px-3.5 py-2.5 text-xs">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={Boolean(values.sandbox_persistent)}
            onChange={(e) => set('sandbox_persistent', e.target.checked)}
          />
          <span>
            <span className="font-medium text-ink">启用持久化 Run 级沙箱会话</span>
            <span className="mt-0.5 block text-ink-muted">
              同一次 Run 多次调用 run_python / run_shell 时复用隔离容器，保留 /workspace
              中间文件与已安装依赖，Run 结束时统一销毁。
            </span>
          </span>
        </label>
      )}

      <div>
        <div className="mb-2 flex items-center justify-between">
          <span className="text-ui font-medium text-ink-soft">工具白名单</span>
          <span className="text-xs text-ink-faint">
            {toolsLoading ? '加载中…' : `已选 ${values.tools.length} 个`}
          </span>
        </div>
        {toolsError ? (
          <ErrorBanner
            error="工具目录加载失败，暂时无法选择工具"
            retry={() => void refetchTools()}
          />
        ) : (
          <div role="group" aria-label="工具白名单" className="flex flex-wrap gap-2">
            {catalog.map((tool) => {
              const active = values.tools.includes(tool.name)
              return (
                <button
                  key={tool.name}
                  type="button"
                  aria-pressed={active}
                  onClick={() => toggleTool(tool.name)}
                  title={tool.description}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-all duration-150',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40 focus-visible:ring-offset-1',
                    active
                      ? 'border-brand-300 bg-brand-50 text-accent shadow-sm'
                      : 'border-line bg-surface text-ink-muted hover:border-line-strong hover:bg-surface-muted hover:text-ink-soft'
                  )}
                >
                  <Icon name={active ? 'check' : 'plus'} className="h-3 w-3" />
                  <span className="font-mono">{tool.name}</span>
                  <span
                    className={cn(
                      'font-sans text-micro',
                      active ? 'text-brand-400' : 'text-ink-faint'
                    )}
                  >
                    {tool.display_name}
                  </span>
                </button>
              )
            })}
          </div>
        )}
        {toolsLoading && (
          <div className="flex flex-wrap gap-2" aria-hidden="true">
            <Skeleton className="h-8 w-28" />
            <Skeleton className="h-8 w-24" />
            <Skeleton className="h-8 w-32" />
          </div>
        )}
        {values.tools.length === 0 && !toolsError && (
          <p className="mt-2 flex items-center gap-1.5 text-xs text-signal-ink">
            <Icon name="alert-triangle" className="h-3.5 w-3.5" />
            未选择工具时，Agent 只能用模型自身知识作答
          </p>
        )}
        {toolsFootnote && <div className="mt-2 text-xs text-ink-faint">{toolsFootnote}</div>}
        {showApproval && values.tools.length > 0 && (
          <div className="mt-3 rounded-lg border border-line bg-surface-muted/50 p-3">
            <p className="text-ui font-medium text-ink-soft">需人工审批的工具</p>
            <p className="mt-0.5 text-xs text-ink-faint">
              勾选后，Agent 调用这些工具前运行会暂停，等你在运行详情页批准或拒绝。
            </p>
            <div role="group" aria-label="需审批工具" className="mt-2 flex flex-wrap gap-2">
              {values.tools.map((tool) => {
                const on = values.approval_tools?.includes(tool) ?? false
                return (
                  <button
                    key={tool}
                    type="button"
                    aria-pressed={on}
                    onClick={() => toggleApproval(tool)}
                    className={cn(
                      'inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 font-mono text-xs transition-colors',
                      on
                        ? 'border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200'
                        : 'border-line bg-surface text-ink-muted hover:bg-surface-muted'
                    )}
                  >
                    <Icon name={on ? 'lock' : 'plus'} className="h-3 w-3" />
                    {tool}
                  </button>
                )
              })}
            </div>
          </div>
        )}
      </div>

      {variableKeys.length > 0 && (
        <fieldset className="space-y-3 rounded-xl border border-brand-200/70 bg-surface-brand/40 p-4">
          <legend className="px-1.5 text-ui font-medium text-accent">
            模板变量填充（实例化时替换 {'{{var}}'} 占位符）
          </legend>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {variableKeys.map((key) => {
              const rawMeta = templateVariablesSchema?.[key]
              const meta =
                rawMeta && typeof rawMeta === 'object' && !Array.isArray(rawMeta)
                  ? (rawMeta as { label?: string; default?: string; required?: boolean })
                  : {}
              return (
                <Input
                  key={key}
                  label={meta.label ? `${meta.label} (${key})` : key}
                  required={Boolean(meta.required)}
                  value={values.variables?.[key] ?? (meta.default ? String(meta.default) : '')}
                  onChange={(e) =>
                    set('variables', {
                      ...(values.variables ?? {}),
                      [key]: e.target.value,
                    })
                  }
                  placeholder={meta.default ? `默认：${meta.default}` : `输入 ${key} 的值`}
                />
              )
            })}
          </div>
        </fieldset>
      )}

      <div className="space-y-3 rounded-xl border border-line bg-surface-muted/40 p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Select
            id={`${idPrefix}-runtime-type`}
            label="执行运行时（内置 ReAct / BYOA Coding Agent）"
            value={values.runtime_type ?? 'react'}
            onChange={(e) => {
              const next = e.target.value as AgentRuntimeType
              set('runtime_type', next)
              if (next === 'react') {
                set('runtime_config', null)
              } else if (next !== 'custom_cli' && values.runtime_config?.command !== undefined) {
                const rest = { ...values.runtime_config }
                delete rest.command
                set('runtime_config', Object.keys(rest).length ? rest : null)
              }
            }}
          >
            {BYOA_RUNTIME_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </Select>

          {(values.runtime_type ?? 'react') !== 'react' && (
            <Input
              id={`${idPrefix}-byoa-test-cmd`}
              label="自动验证测试命令（可选，覆盖项目默认）"
              value={String(values.runtime_config?.test_command ?? '')}
              onChange={(e) => {
                const nextCfg = { ...(values.runtime_config ?? {}) }
                if (e.target.value.trim()) {
                  nextCfg.test_command = e.target.value
                } else {
                  delete nextCfg.test_command
                }
                set('runtime_config', Object.keys(nextCfg).length ? nextCfg : null)
              }}
              placeholder="例如：pytest -q 或 npm test"
            />
          )}
        </div>

        {(values.runtime_type ?? 'react') === 'custom_cli' && (
          <Input
            id={`${idPrefix}-byoa-custom-cmd`}
            label="自定义 CLI 命令模板（必填，支持 {prompt_file}）"
            required
            value={String(values.runtime_config?.command ?? '')}
            error={
              touched && !String(values.runtime_config?.command ?? '').trim()
                ? '使用 custom_cli 时必须填写命令模板'
                : null
            }
            onChange={(e) =>
              set('runtime_config', {
                ...(values.runtime_config ?? {}),
                command: e.target.value,
              })
            }
            placeholder="例如：my-coder --task-file {prompt_file}"
            hint="Prompt 会写入 /workspace/inputs/.aw_prompt.txt 并经安全引用传入，统一纳入配额、WebSocket 日志与 Diff 采集"
          />
        )}

        {(values.runtime_type ?? 'react') !== 'react' && (
          <p className="text-xs text-ink-muted">
            已选择 BYOA 外部运行时：派发到绑定了 Git
            仓库的项目时，将在独立分支/隔离沙箱中修改代码、运行测试并自动在 Run 详情页生成 Code Diff
            与一键提 PR 入口。
          </p>
        )}
      </div>

      <div className="space-y-4 rounded-xl border border-line bg-surface-muted/40 p-4">
        <Textarea
          id={`${idPrefix}-output-schema`}
          label="结构化输出契约（JSON Schema，可选）"
          value={outputSchemaText}
          onChange={(e) =>
            syncJsonField(
              e.target.value,
              'output_schema',
              setOutputSchemaText,
              setOutputSchemaErr,
              varsSchemaErr
            )
          }
          error={outputSchemaErr}
          rows={3}
          placeholder='{"type":"object","properties":{"score":{"type":"number"},"decision":{"type":"string"}}}'
          hint="配置后将约束 Agent 输出结构化 JSON 并自动解析为 result.structured_output，供工作流 json_path 条件边零 LLM 路由"
          className="font-mono text-xs"
        />

        {showVariablesSchema && (
          <Textarea
            id={`${idPrefix}-variables-schema`}
            label="模板变量定义（variables_schema JSON，可选）"
            value={varsSchemaText}
            onChange={(e) =>
              syncJsonField(
                e.target.value,
                'variables_schema',
                setVarsSchemaText,
                setVarsSchemaErr,
                outputSchemaErr
              )
            }
            error={varsSchemaErr}
            rows={3}
            placeholder='{"team":{"label":"所属团队","default":"研发部","required":true}}'
            hint="配合系统提示词中的 {{team}} 占位符，实例化模板时自动弹出变量输入框"
            className="font-mono text-xs"
          />
        )}
      </div>
    </div>
  )
}

/** 提交栏：sticky 变体给长表单（AgentForm），普通变体给模板弹窗。 */
export function ConfigSubmitBar({
  onCancel,
  submitting,
  submitLabel,
  submittingLabel,
  sticky,
  hint,
}: {
  onCancel: () => void
  submitting?: boolean
  submitLabel: string
  submittingLabel: string
  sticky?: boolean
  hint?: ReactNode
}) {
  return (
    <div
      className={cn(
        'flex items-center justify-between gap-2 border-t border-line-subtle pt-4',
        sticky &&
          'sticky bottom-0 -mx-5 -mb-5 rounded-b-xl border-t bg-surface/95 px-5 py-3 backdrop-blur'
      )}
    >
      {hint ? <span className="hidden text-micro text-ink-faint sm:inline">{hint}</span> : <span />}
      <div className="flex items-center gap-2">
        <Button type="button" variant="secondary" onClick={onCancel}>
          取消
        </Button>
        <Button type="submit" variant="primary" loading={submitting} leftIcon="check">
          {submitting ? submittingLabel : submitLabel}
        </Button>
      </div>
    </div>
  )
}
