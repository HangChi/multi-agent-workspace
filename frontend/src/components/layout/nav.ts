/**
 * 导航结构（单一真实来源）。
 *
 * 设计原则：
 * 1. 主导航（MAIN_NAV）只保留 5 个高频业务工作区（看板、仪表盘、Agent、组、项目），
 *    其中 Agent 模板已归入「Agent 管理」子页签，避免主模块与设置跨区重复。
 * 2. 设置模块（SETTINGS_NAV）按职能划分为三组：
 *    - 个人与偏好：通用设置、通知渠道
 *    - 自动化与扩展：定时调度、工具市场
 *    - 组织与安全：邀请与准入（成员侧为邀请码申请）、组织架构、安全与审计
 */

import type { IconName } from '../ui/Icons'

export type SettingsSectionKey = 'personal' | 'workspace' | 'governance'

export interface NavItem {
  to: string
  label: string
  /** 管理员视角下的差异化标题（如「邀请码申请」在管理员侧涵盖发码与审批，称「邀请与准入」） */
  adminLabel?: string
  /** 侧栏与面包屑共用的短名（缺省用 label） */
  shortLabel?: string
  adminShortLabel?: string
  icon: IconName
  /** 精确匹配路由（首页用，否则任何路径都会高亮它） */
  end?: boolean
  adminOnly?: boolean
  memberOnly?: boolean
  section?: SettingsSectionKey
  description?: string
  adminDescription?: string
}

export const SETTINGS_SECTIONS: { key: SettingsSectionKey; label: string }[] = [
  { key: 'personal', label: '个人与偏好' },
  { key: 'workspace', label: '自动化与扩展' },
  { key: 'governance', label: '组织与安全' },
]

/** 主导航：日常真正会反复切换的入口。 */
export const MAIN_NAV: NavItem[] = [
  { to: '/', label: '需求看板', shortLabel: '看板', icon: 'grid', end: true },
  { to: '/dashboard', label: '仪表盘', icon: 'activity' },
  { to: '/agents', label: 'Agent 管理', shortLabel: 'Agent', icon: 'bot', memberOnly: true },
  { to: '/groups', label: 'Agent 组', shortLabel: '组', icon: 'users', memberOnly: true },
  {
    to: '/projects',
    label: '项目管理',
    shortLabel: '项目',
    icon: 'layers',
  },
]

/** 设置二级导航：按「个人偏好 / 自动化扩展 / 组织与安全」分层组织。 */
export const SETTINGS_NAV: NavItem[] = [
  {
    to: '/settings/general',
    label: '通用设置',
    shortLabel: '通用',
    icon: 'settings',
    section: 'personal',
    description: '外观主题、账号会话与系统基础信息',
  },
  {
    to: '/settings/notifications',
    label: '通知渠道',
    shortLabel: '通知',
    icon: 'send',
    memberOnly: true,
    section: 'personal',
    description: '把站内通知接到企业微信、飞书机器人或内部网关',
  },
  {
    to: '/settings/schedules',
    label: '定时调度',
    shortLabel: '调度',
    icon: 'clock',
    memberOnly: true,
    section: 'workspace',
    description: '按 Cron 周期自动创建需求并派发执行',
  },
  {
    to: '/settings/marketplace',
    label: '工具市场',
    shortLabel: '工具',
    icon: 'plug',
    memberOnly: true,
    section: 'workspace',
    description: '浏览并安装已审核的第三方 MCP 工具',
  },
  {
    to: '/settings/integrations',
    label: '开放集成',
    shortLabel: '集成',
    icon: 'key',
    memberOnly: true,
    section: 'workspace',
    description: '管理开放 API Key、入站 Webhook 触发器、IM 双向机器人与 OpenAI/A2A 发布',
  },
  {
    to: '/settings/evals',
    label: '评测调优',
    shortLabel: '评测',
    icon: 'sparkles',
    memberOnly: true,
    section: 'workspace',
    description: '管理回归测试集与断言规则，批量对比不同提示词/模型的效果与成本',
  },
  {
    to: '/settings/skills',
    label: '技能与扩展',
    shortLabel: '技能',
    icon: 'layers',
    memberOnly: true,
    section: 'workspace',
    description: '上传 SKILL.md 渐进式技能包与声明式导入 OpenAPI / Swagger 工具集',
  },
  {
    to: '/settings/knowledge',
    label: '全局知识库',
    shortLabel: '知识库',
    icon: 'archive',
    memberOnly: true,
    section: 'workspace',
    description: '持久化向量分块知识库、PDF/Docx/Excel 上传、切片预览与召回命中测试',
  },
  {
    to: '/settings/invite-requests',
    label: '邀请码申请',
    adminLabel: '邀请与准入',
    shortLabel: '邀请',
    adminShortLabel: '准入',
    icon: 'key',
    memberOnly: true,
    section: 'governance',
    description: '提交邀请码申请，管理员批准后自动发码',
    adminDescription: '发放与吊销注册邀请码、查看部门名额并审批成员申请',
  },
  {
    to: '/settings/organization',
    label: '组织架构',
    shortLabel: '组织',
    icon: 'users',
    memberOnly: true,
    section: 'governance',
    description: '查看部门树、部门负责人自治与跨部门派单审批',
    adminDescription: '维护部门树、负责人、治理模式、人员归属与跨部门派单审批',
  },
  {
    to: '/settings/admin',
    label: '安全与审计',
    shortLabel: '安全',
    icon: 'shield',
    adminOnly: true,
    section: 'governance',
    description: '全站操作审计日志、外部 MCP 管控与沙箱出站策略',
  },
]

export type Role = 'admin' | 'member' | 'viewer' | undefined

/** 角色过滤：viewer 看不到成员与治理配置，非 admin 看不到组织架构与安全审计。 */
export function canSee(item: NavItem, role: Role): boolean {
  if (item.adminOnly && role !== 'admin') return false
  if (item.memberOnly && role !== 'admin' && role !== 'member') return false
  return true
}

export function filterNav(items: NavItem[], role: Role): NavItem[] {
  return items.filter((item) => canSee(item, role))
}

export function navLabel(item: NavItem, role: Role): string {
  return role === 'admin' && item.adminLabel ? item.adminLabel : item.label
}

export function navShortLabel(item: NavItem, role: Role): string {
  if (role === 'admin' && item.adminShortLabel) return item.adminShortLabel
  return item.shortLabel ?? navLabel(item, role)
}

export function navDescription(item: NavItem, role: Role): string | undefined {
  return role === 'admin' && item.adminDescription ? item.adminDescription : item.description
}

/** 按分组返回当前角色可见的设置导航段（空分组自动剔除）。 */
export function groupSettingsNav(role: Role): {
  key: SettingsSectionKey
  label: string
  items: NavItem[]
}[] {
  const visible = filterNav(SETTINGS_NAV, role)
  return SETTINGS_SECTIONS.map((sec) => ({
    key: sec.key,
    label: sec.label,
    items: visible.filter((item) => item.section === sec.key),
  })).filter((sec) => sec.items.length > 0)
}

/** 当前路径命中的设置条目（设置页内部二级导航高亮用）。 */
export function activeSettingsItem(pathname: string): NavItem | undefined {
  return SETTINGS_NAV.find((item) => pathname.startsWith(item.to))
}
