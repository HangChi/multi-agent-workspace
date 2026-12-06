/** 徽章 / 状态点：全站状态色的唯一出口，避免每处各写一套 bg-xxx-100。 */

import type { ReactNode } from 'react'

import { cn } from './cn'

export type BadgeTone = 'slate' | 'brand' | 'sky' | 'emerald' | 'amber' | 'rose' | 'orange'

/**
 * 状态色需要显式的深色变体：浅色主题用「50 底 + 700 字」，
 * 深色主题换成「500/10 底 + 300 字」，否则浅底会刺眼、深字会看不清。
 */
const TONES: Record<BadgeTone, string> = {
  slate: 'bg-ink/[0.06] text-ink-soft ring-transparent',
  brand: 'bg-brand-50 text-accent ring-brand-200/60',
  sky: 'bg-sky-50 text-sky-800 ring-sky-200/60 dark:bg-sky-500/10 dark:text-sky-300 dark:ring-sky-500/20',
  emerald:
    'bg-emerald-50 text-emerald-800 ring-emerald-200/60 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/20',
  // amber = 信号琥珀：运行中 / 等待人工
  amber: 'bg-signal-soft text-signal-ink ring-signal/30',
  rose: 'bg-rose-50 text-rose-700 ring-rose-200/60 dark:bg-rose-500/10 dark:text-rose-300 dark:ring-rose-500/20',
  orange:
    'bg-orange-50 text-orange-800 ring-orange-200/60 dark:bg-orange-500/10 dark:text-orange-300 dark:ring-orange-500/20',
}

const DOTS: Record<BadgeTone, string> = {
  slate: 'bg-ink-faint',
  brand: 'bg-brand-500',
  sky: 'bg-sky-500',
  emerald: 'bg-emerald-500',
  amber: 'bg-signal',
  rose: 'bg-rose-500',
  orange: 'bg-orange-500',
}

interface BadgeProps {
  tone?: BadgeTone
  /** 前置状态圆点 */
  dot?: boolean
  /** 圆点呼吸动画（执行中状态用） */
  pulse?: boolean
  size?: 'sm' | 'md'
  className?: string
  children: ReactNode
}

export function Badge({
  tone = 'slate',
  dot,
  pulse,
  size = 'sm',
  className,
  children,
}: BadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap rounded-[5px] font-medium ring-1 ring-inset',
        size === 'sm' ? 'px-1.5 py-px text-xs' : 'px-2 py-0.5 text-ui',
        TONES[tone],
        className
      )}
    >
      {dot && (
        <span className="relative flex h-1.5 w-1.5 shrink-0">
          <span
            className={cn(
              'relative h-1.5 w-1.5 rounded-full',
              DOTS[tone],
              pulse && 'signal-breathe'
            )}
          />
        </span>
      )}
      {children}
    </span>
  )
}
