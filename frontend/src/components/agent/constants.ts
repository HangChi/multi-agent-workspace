/**
 * Agent / 模板共用的常量与值类型（单一真实来源）。
 *
 * 此前 AgentForm 与 TemplateForm 各自复制了一份 MODELS 和默认值，
 * 改一处漏一处必然漂移；本文件是两边唯一的来源。
 */

// 与后端 LLM_BASE_URL 指向的 OpenAI 兼容端点保持一致：这几种都实测过
// 普通对话 + function calling。改这里要同步改 deploy/.env 的 LLM_MODEL 兜底值。
export const MODELS = [
  'Deepseek-V4.1-Flash',
  'DeepSeek-V4-Pro-0813',
  'GLM-5.3',
  'Kimi-K3',
  'qwen-flash',
  'doubao-seed-2.0-pro',
]

import type { AgentRuntimeType } from '../../api/agents'

export const BYOA_RUNTIME_OPTIONS: { value: AgentRuntimeType; label: string; hint: string }[] = [
  { value: 'react', label: '内置 ReAct 循环（默认）', hint: '平台内置多步推理与工具调用引擎' },
  {
    value: 'claude_code',
    label: 'Claude Code CLI (BYOA)',
    hint: '在隔离沙箱中运行 Anthropic Claude Code',
  },
  { value: 'codex_cli', label: 'Codex CLI (BYOA)', hint: '在隔离沙箱中运行 OpenAI Codex CLI' },
  { value: 'gemini_cli', label: 'Gemini CLI (BYOA)', hint: '在隔离沙箱中运行 Google Gemini CLI' },
  {
    value: 'openhands',
    label: 'OpenHands Runtime (BYOA)',
    hint: '在隔离沙箱中运行 OpenHands Coding Agent',
  },
  {
    value: 'custom_cli',
    label: '自定义 Coding CLI (BYOA)',
    hint: '自定义受控沙箱命令模板（支持 {prompt_file}）',
  },
]

/** Agent 与模板的配置字段逐字同义（模板即配置快照），共用同一值类型。 */
export interface AgentConfigValues {
  name: string
  description: string | null
  system_prompt: string
  model: string
  temperature: number
  max_steps: number
  max_run_seconds: number
  tools: string[]
  cost_limit_cents: number
  egress_mode: 'default' | 'restricted'
  /** 033 / P0：调用前需人工审批的工具（Agent 与模板共用） */
  approval_tools?: string[]
  /** P2：结构化 JSON Schema 输出契约 */
  output_schema?: Record<string, unknown> | null
  /** 046：Run 生命周期持久沙箱会话 */
  sandbox_persistent?: boolean
  /** 048：BYOA 外部 Coding Agent 运行时类型与附加配置 */
  runtime_type?: AgentRuntimeType
  runtime_config?: Record<string, unknown> | null
  /** P2：模板变量定义（仅模板编辑表单使用） */
  variables_schema?: Record<string, unknown> | null
  /** P2：从模板实例化时填写的 {{var}} 变量值映射 */
  variables?: Record<string, string>
}

export const CONFIG_DEFAULTS: AgentConfigValues = {
  name: '',
  description: null,
  system_prompt: '',
  model: MODELS[0],
  temperature: 0.7,
  max_steps: 10,
  max_run_seconds: 300,
  tools: [],
  cost_limit_cents: 500,
  egress_mode: 'default',
  sandbox_persistent: false,
  runtime_type: 'react',
  runtime_config: null,
}
