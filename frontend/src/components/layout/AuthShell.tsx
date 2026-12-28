/**
 * 认证页外壳：左侧墨色调度面板（大屏，步进轨演示）+ 右侧表单区。
 *
 * 小屏隐藏品牌区，只在表单上方保留一枚标识，避免内容被挤到首屏之外。
 */

import type { ReactNode } from 'react'

import { LogoMark, LogoWordmark } from '../ui/Logo'
import { StepTrack } from '../ui/StepTrack'
import type { StepTrackStep } from '../ui/StepTrack'
import { ThemeToggle } from '../ui/ThemeToggle'
import { useT } from '../../i18n'

/** 登录页演示：三条「派发中」的运行，用步进轨展示 Agent 如何一步步执行。
 *  数据是静态示意，不是实时数据。 */
const DEMO_RUNS: {
  title: string
  agent: string
  cost: string
  steps: StepTrackStep[]
  cap: number
}[] = [
  {
    title: '整理上周客诉并归类',
    agent: '客服分析 Agent',
    cost: '¥0.042',
    cap: 12,
    steps: [
      { kind: 'llm', status: 'completed' },
      { kind: 'tool', status: 'completed' },
      { kind: 'llm', status: 'completed' },
      { kind: 'tool', status: 'completed' },
      { kind: 'tool', status: 'completed' },
      { kind: 'llm', status: 'running' },
    ],
  },
  {
    title: '生成 Q4 渠道周报',
    agent: '报表流水线 · 3 个成员',
    cost: '¥0.118',
    cap: 10,
    steps: [
      { kind: 'llm', status: 'completed' },
      { kind: 'tool', status: 'completed' },
      { kind: 'llm', status: 'completed' },
      { kind: 'tool', status: 'completed' },
      { kind: 'llm', status: 'completed' },
      { kind: 'tool', status: 'completed' },
      { kind: 'llm', status: 'completed' },
      { kind: 'final', status: 'completed' },
    ],
  },
  {
    title: '核对合同条款差异',
    agent: '法务助手 Agent',
    cost: '¥0.009',
    cap: 8,
    steps: [
      { kind: 'llm', status: 'completed' },
      { kind: 'tool', status: 'running' },
    ],
  },
]

const STRATEGIES = ['直接', '广播', '流水线', '智能路由']

interface AuthShellProps {
  title: string
  subtitle: string
  children: ReactNode
  footer?: ReactNode
}

export function AuthShell({ title, subtitle, children, footer }: AuthShellProps) {
  const t = useT()
  return (
    <div className="grid min-h-screen bg-canvas lg:grid-cols-[1.05fr_1fr]">
      {/* 品牌区：墨色调度面板 + 步进轨演示（固定深色，不随主题变） */}
      <aside className="relative hidden overflow-hidden bg-[#0E0F13] text-[#EAECF1] lg:flex lg:flex-col lg:justify-between">
        <div className="relative z-10 flex items-center gap-2.5 p-10 xl:p-14">
          <LogoMark size={32} />
          <span className="font-display text-base font-semibold tracking-tight">
            {t('brand.name')}
          </span>
        </div>

        <div className="relative z-10 px-10 xl:px-14">
          <h2 className="max-w-md font-display text-[2rem] font-semibold leading-tight tracking-[-0.02em]">
            {t('auth.shell.headline1')}
            <br />
            {t('auth.shell.headline2')}
          </h2>
          <p className="mt-3 max-w-md text-sm leading-relaxed text-[#9CA2AE]">
            {t('auth.shell.subhead')}
          </p>

          {/* 演示面板 */}
          <div className="mt-9 max-w-lg rounded-xl border border-white/10 bg-white/[0.03]">
            <div className="flex items-center justify-between border-b border-white/10 px-4 py-2.5">
              <span className="text-xs font-medium text-[#9CA2AE]">
                {t('auth.shell.runningTitle')}
              </span>
              <span className="font-mono text-2xs text-[#6B7280]">{t('auth.shell.demoTag')}</span>
            </div>
            <ul className="divide-y divide-white/[0.06]">
              {DEMO_RUNS.map((r) => (
                <li key={r.title} className="px-4 py-3.5">
                  <div className="flex items-baseline justify-between gap-3">
                    <span className="truncate text-sm font-medium">{r.title}</span>
                    <span className="shrink-0 font-mono text-xs text-[#9CA2AE]">{r.cost}</span>
                  </div>
                  <div className="mb-2 mt-0.5 flex items-center justify-between gap-3 text-xs text-[#6B7280]">
                    <span className="truncate">{r.agent}</span>
                    <span className="shrink-0 font-mono">
                      {r.steps.length}/{r.cap}
                    </span>
                  </div>
                  <div className="[--ink-muted:156_162_174] [--line-strong:56_60_72] [--brand-600:128_128_255]">
                    <StepTrack steps={r.steps} capacity={r.cap} size="sm" label={r.title} />
                  </div>
                </li>
              ))}
            </ul>
          </div>

          <p className="mt-5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-[#6B7280]">
            编排策略
            {STRATEGIES.map((s) => (
              <span key={s} className="rounded border border-white/10 px-1.5 py-px text-[#9CA2AE]">
                {s}
              </span>
            ))}
          </p>
        </div>

        <div className="relative z-10 p-10 text-xs text-[#8C92A0] xl:p-14">
          © {new Date().getFullYear()} Agent 工作台 · 内部协作平台
        </div>
      </aside>

      {/* 表单区：移动端靠上对齐（避免垂直居中把标题挤到屏幕中部），大屏再居中。
          底色用 canvas + 极淡的冷色渐晕，与登录后的界面同源 ——
          纯白会显得这里像另一套产品。 */}
      <main className="relative flex min-h-screen flex-col justify-start bg-canvas px-5 pb-10 pt-14 sm:px-8 lg:justify-center lg:py-10">
        <div className="absolute right-4 top-4 sm:right-6 sm:top-6">
          <ThemeToggle />
        </div>
        <div className="relative mx-auto w-full max-w-[400px]">
          <div className="mb-8 flex items-center gap-2.5 lg:hidden">
            <LogoWordmark size={34} />
          </div>

          <h1 className="font-display text-page-title font-semibold text-ink">{title}</h1>
          <p className="mt-2 text-ui leading-relaxed text-ink-muted">{subtitle}</p>

          <div className="mt-7">{children}</div>

          {footer && (
            <div className="mt-7 border-t border-line-subtle pt-5 text-center text-ui text-ink-muted">
              {footer}
            </div>
          )}
        </div>
      </main>
    </div>
  )
}
