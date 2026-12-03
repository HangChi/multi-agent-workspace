/**
 * 品牌标识。
 *
 * 图形语义：一个「A」（Agent）由三段路径连成，顶点与两端各有一个节点 ——
 * 既像字母 A，也像「一个需求被路由到多个 Agent」的编排拓扑；
 * 节点用实心圆、路径用圆头描边，16px 下仍然清晰。
 *
 * 「调度台」版：墨色方块 + 白色路径 + 群青落点，不再用蓝色渐变。
 * 颜色固定，不随主题变色；深色底上靠一圈极淡描边与背景分开。
 */

import { cn } from './cn'

interface LogoMarkProps {
  /** 像素尺寸（正方形） */
  size?: number
  className?: string
  /** 无障碍名称；纯装饰场景传空字符串 */
  title?: string
}

export function LogoMark({ size = 32, className, title = 'Agent 工作台' }: LogoMarkProps) {
  return (
    <svg
      viewBox="0 0 32 32"
      width={size}
      height={size}
      className={cn('shrink-0', className)}
      role={title ? 'img' : 'presentation'}
      aria-label={title || undefined}
      aria-hidden={title ? undefined : true}
    >
      <rect width="32" height="32" rx="8" fill="#15171C" />
      <rect
        x="0.5"
        y="0.5"
        width="31"
        height="31"
        rx="7.5"
        fill="none"
        stroke="#ffffff"
        strokeOpacity="0.1"
      />

      {/* A 的两条腿：从顶点向两个 Agent 节点分叉 */}
      <path
        d="M10.4 23.6 16 9.4l5.6 14.2"
        fill="none"
        stroke="#fff"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* A 的横杠 */}
      <path d="M12.5 18.2h7" stroke="#fff" strokeWidth="2.1" strokeLinecap="round" opacity="0.9" />

      {/* 两个端点节点：路由的落点（群青 / 信号琥珀） */}
      <circle cx="10.4" cy="23.6" r="2.6" fill="#7B7BFF" />
      <circle cx="21.6" cy="23.6" r="2.6" fill="#F0A01A" />
    </svg>
  )
}

/** 标识 + 文字组合，用于顶栏与登录页。 */
export function LogoWordmark({
  size = 30,
  className,
  textClassName,
}: {
  size?: number
  className?: string
  textClassName?: string
}) {
  return (
    <span className={cn('flex items-center gap-2.5', className)}>
      <LogoMark size={size} />
      <span className={cn('flex items-baseline gap-1 text-[15px] leading-none', textClassName)}>
        <span className="font-display font-semibold tracking-tight text-ink">Agent</span>
        <span className="font-normal text-ink-muted">工作台</span>
      </span>
    </span>
  )
}
