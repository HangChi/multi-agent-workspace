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
import type { Locale } from '../../stores/localeStore'
import { translate } from '../../i18n'

export type SettingsSectionKey = 'personal' | 'workspace' | 'governance'

export interface NavItem {
  to: string
  label: string
  labelKey?: string
  /** 管理员视角下的差异化标题（如「邀请码申请」在管理员侧涵盖发码与审批，称「邀请与准入」） */
  adminLabel?: string
  adminLabelKey?: string
  /** 侧栏与面包屑共用的短名（缺省用 label） */
  shortLabel?: string
  shortLabelKey?: string
  adminShortLabel?: string
  adminShortLabelKey?: string
  icon: IconName
  /** 精确匹配路由（首页用，否则任何路径都会高亮它） */
  end?: boolean
  adminOnly?: boolean
  memberOnly?: boolean
  section?: SettingsSectionKey
  description?: string
  descriptionKey?: string
  adminDescription?: string
  adminDescriptionKey?: string
}

export const SETTINGS_SECTIONS: { key: SettingsSectionKey; label: string; labelKey: string }[] = [
  { key: 'personal', label: '个人与偏好', labelKey: 'settings.section.personal' },
  { key: 'workspace', label: '自动化与扩展', labelKey: 'settings.section.workspace' },
  { key: 'governance', label: '组织与安全', labelKey: 'settings.section.governance' },
]

/** 主导航：日常真正会反复切换的入口。 */
export const MAIN_NAV: NavItem[] = [
  {
    to: '/',
    label: '需求看板',
    labelKey: 'nav.board',
    shortLabel: '看板',
    shortLabelKey: 'nav.board.short',
    icon: 'grid',
    end: true,
  },
  {
    to: '/dashboard',
    label: '仪表盘',
    labelKey: 'nav.dashboard',
    icon: 'activity',
  },
  {
    to: '/agents',
    label: 'Agent 管理',
    labelKey: 'nav.agents',
    shortLabel: 'Agent',
    shortLabelKey: 'nav.agents.short',
    icon: 'bot',
    memberOnly: true,
  },
  {
    to: '/groups',
    label: 'Agent 组',
    labelKey: 'nav.groups',
    shortLabel: '组',
    shortLabelKey: 'nav.groups.short',
    icon: 'users',
    memberOnly: true,
  },
  {
    to: '/projects',
    label: '项目管理',
    labelKey: 'nav.projects',
    shortLabel: '项目',
    shortLabelKey: 'nav.projects.short',
    icon: 'layers',
  },
]

/** 设置二级导航：按「个人偏好 / 自动化扩展 / 组织与安全」分层组织。 */
export const SETTINGS_NAV: NavItem[] = [
  {
    to: '/settings/general',
    label: '通用设置',
    labelKey: 'settings.nav.general',
    shortLabel: '通用',
    shortLabelKey: 'settings.nav.general.short',
    icon: 'settings',
    section: 'personal',
    description: '外观主题、账号会话与系统基础信息',
    descriptionKey: 'settings.nav.general.desc',
  },
  {
    to: '/settings/notifications',
    label: '通知渠道',
    labelKey: 'settings.nav.notifications',
    shortLabel: '通知',
    shortLabelKey: 'settings.nav.notifications.short',
    icon: 'send',
    memberOnly: true,
    section: 'personal',
    description: '把站内通知接到企业微信、飞书机器人或内部网关',
    descriptionKey: 'settings.nav.notifications.desc',
  },
  {
    to: '/settings/schedules',
    label: '定时调度',
    labelKey: 'settings.nav.schedules',
    shortLabel: '调度',
    shortLabelKey: 'settings.nav.schedules.short',
    icon: 'clock',
    memberOnly: true,
    section: 'workspace',
    description: '按 Cron 周期自动创建需求或运行巡检心跳',
    descriptionKey: 'settings.nav.schedules.desc',
  },
  {
    to: '/settings/batches',
    label: '批量任务',
    labelKey: 'settings.nav.batches',
    shortLabel: '批处理',
    shortLabelKey: 'settings.nav.batches.short',
    icon: 'layers',
    memberOnly: true,
    section: 'workspace',
    description: '上传 CSV/Excel 按行并发派发 Agent 并汇总导出结果',
    descriptionKey: 'settings.nav.batches.desc',
  },
  {
    to: '/settings/marketplace',
    label: '工具市场',
    labelKey: 'settings.nav.marketplace',
    shortLabel: '工具',
    shortLabelKey: 'settings.nav.marketplace.short',
    icon: 'plug',
    memberOnly: true,
    section: 'workspace',
    description: '浏览并安装已审核的第三方 MCP 工具',
    descriptionKey: 'settings.nav.marketplace.desc',
  },
  {
    to: '/settings/integrations',
    label: '开放集成',
    labelKey: 'settings.nav.integrations',
    shortLabel: '集成',
    shortLabelKey: 'settings.nav.integrations.short',
    icon: 'key',
    memberOnly: true,
    section: 'workspace',
    description: '管理开放 API Key、入站 Webhook 触发器、IM 双向机器人与 OpenAI/A2A 发布',
    descriptionKey: 'settings.nav.integrations.desc',
  },
  {
    to: '/settings/evals',
    label: '评测调优',
    labelKey: 'settings.nav.evals',
    shortLabel: '评测',
    shortLabelKey: 'settings.nav.evals.short',
    icon: 'sparkles',
    memberOnly: true,
    section: 'workspace',
    description: '管理回归测试集与断言规则，批量对比不同提示词/模型的效果与成本',
    descriptionKey: 'settings.nav.evals.desc',
  },
  {
    to: '/settings/skills',
    label: '技能与扩展',
    labelKey: 'settings.nav.skills',
    shortLabel: '技能',
    shortLabelKey: 'settings.nav.skills.short',
    icon: 'layers',
    memberOnly: true,
    section: 'workspace',
    description: '上传 SKILL.md 渐进式技能包与声明式导入 OpenAPI / Swagger 工具集',
    descriptionKey: 'settings.nav.skills.desc',
  },
  {
    to: '/settings/knowledge',
    label: '全局知识库',
    labelKey: 'settings.nav.knowledge',
    shortLabel: '知识库',
    shortLabelKey: 'settings.nav.knowledge.short',
    icon: 'archive',
    memberOnly: true,
    section: 'workspace',
    description: '持久化向量分块知识库、PDF/Docx/PPTX/Excel 上传、切片预览与召回命中测试',
    descriptionKey: 'settings.nav.knowledge.desc',
  },
  {
    to: '/settings/invite-requests',
    label: '邀请码申请',
    labelKey: 'settings.nav.invites',
    adminLabel: '邀请与准入',
    adminLabelKey: 'settings.nav.invites.admin',
    shortLabel: '邀请',
    shortLabelKey: 'settings.nav.invites.short',
    adminShortLabel: '准入',
    adminShortLabelKey: 'settings.nav.invites.adminShort',
    icon: 'key',
    memberOnly: true,
    section: 'governance',
    description: '提交邀请码申请，管理员批准后自动发码',
    descriptionKey: 'settings.nav.invites.desc',
    adminDescription: '发放与吊销注册邀请码、查看部门名额并审批成员申请',
    adminDescriptionKey: 'settings.nav.invites.adminDesc',
  },
  {
    to: '/settings/organization',
    label: '组织架构',
    labelKey: 'settings.nav.organization',
    shortLabel: '组织',
    shortLabelKey: 'settings.nav.organization.short',
    icon: 'users',
    memberOnly: true,
    section: 'governance',
    description: '查看部门树、部门负责人自治与跨部门派单审批',
    descriptionKey: 'settings.nav.organization.desc',
    adminDescription: '维护部门树、负责人、治理模式、人员归属与跨部门派单审批',
    adminDescriptionKey: 'settings.nav.organization.adminDesc',
  },
  {
    to: '/settings/admin',
    label: '安全与审计',
    labelKey: 'settings.nav.admin',
    shortLabel: '安全',
    shortLabelKey: 'settings.nav.admin.short',
    icon: 'shield',
    adminOnly: true,
    section: 'governance',
    description: '全站操作审计日志、外部 MCP 管控与沙箱出站策略',
    descriptionKey: 'settings.nav.admin.desc',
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

export function navLabel(item: NavItem, role: Role, locale: Locale = 'zh-CN'): string {
  if (role === 'admin' && item.adminLabel) {
    return item.adminLabelKey
      ? translate(locale, item.adminLabelKey, undefined, item.adminLabel)
      : item.adminLabel
  }
  return item.labelKey ? translate(locale, item.labelKey, undefined, item.label) : item.label
}

export function navShortLabel(item: NavItem, role: Role, locale: Locale = 'zh-CN'): string {
  if (role === 'admin' && item.adminShortLabel) {
    return item.adminShortLabelKey
      ? translate(locale, item.adminShortLabelKey, undefined, item.adminShortLabel)
      : item.adminShortLabel
  }
  if (item.shortLabel) {
    return item.shortLabelKey
      ? translate(locale, item.shortLabelKey, undefined, item.shortLabel)
      : item.shortLabel
  }
  return navLabel(item, role, locale)
}

export function navDescription(
  item: NavItem,
  role: Role,
  locale: Locale = 'zh-CN'
): string | undefined {
  if (role === 'admin' && item.adminDescription) {
    return item.adminDescriptionKey
      ? translate(locale, item.adminDescriptionKey, undefined, item.adminDescription)
      : item.adminDescription
  }
  if (item.description) {
    return item.descriptionKey
      ? translate(locale, item.descriptionKey, undefined, item.description)
      : item.description
  }
  return undefined
}

/** 按分组返回当前角色可见的设置导航段（空分组自动剔除）。 */
export function groupSettingsNav(
  role: Role,
  locale: Locale = 'zh-CN'
): {
  key: SettingsSectionKey
  label: string
  items: NavItem[]
}[] {
  const visible = filterNav(SETTINGS_NAV, role)
  return SETTINGS_SECTIONS.map((sec) => ({
    key: sec.key,
    label: translate(locale, sec.labelKey, undefined, sec.label),
    items: visible.filter((item) => item.section === sec.key),
  })).filter((sec) => sec.items.length > 0)
}

/** 当前路径命中的设置条目（设置页内部二级导航高亮用）。 */
export function activeSettingsItem(pathname: string): NavItem | undefined {
  return SETTINGS_NAV.find((item) => pathname.startsWith(item.to))
}
