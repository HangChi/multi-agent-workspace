/** 轻量中/英文双语词典与 Hook（049，零外部重型依赖）。 */

import { useLocaleStore, type Locale } from '../stores/localeStore'

const MESSAGES: Record<Locale, Record<string, string>> = {
  'zh-CN': {
    'settings.language.title': '界面语言',
    'settings.language.desc': '切换工作台核心界面与移动端审批收件箱的显示语言。',
    'approvals.title': '移动审批收件箱',
    'approvals.subtitle': '快速处理待人工确认的高危工具调用与补充信息请求。',
    'approvals.empty': '当前没有待审批的运行任务',
    'approvals.emptyDesc':
      '当 Agent 触发高风险工具门禁或等待人工确认时，会自动出现在此处供快速审批。',
    'approvals.refresh': '刷新',
    'approvals.pendingBadge': '待审批',
    'approvals.humanIntervention': '人工介入',
    'approvals.viewFullRun': '查看完整运行 →',
    'approvals.noteLabel': '审批备注（可选）',
    'approvals.notePlaceholder': '可选填写批准或拒绝理由…',
    'approvals.approve': '批准继续',
    'approvals.reject': '拒绝执行',
    'approvals.approvedToast': '已批准并恢复执行',
    'approvals.rejectedToast': '已拒绝该工具调用',
  },
  'en-US': {
    'settings.language.title': 'Interface Language',
    'settings.language.desc':
      'Switch display language for workbench preferences and mobile approvals.',
    'approvals.title': 'Mobile Approval Inbox',
    'approvals.subtitle': 'Quickly approve or reject pending high-risk tool calls on the go.',
    'approvals.empty': 'No pending runs awaiting approval',
    'approvals.emptyDesc':
      'Runs waiting for high-risk tool approval or human confirmation will appear here automatically.',
    'approvals.refresh': 'Refresh',
    'approvals.pendingBadge': 'Pending',
    'approvals.humanIntervention': 'Human Input',
    'approvals.viewFullRun': 'View Run →',
    'approvals.noteLabel': 'Approval Note (optional)',
    'approvals.notePlaceholder': 'Optional reason for approving or rejecting…',
    'approvals.approve': 'Approve',
    'approvals.reject': 'Reject',
    'approvals.approvedToast': 'Approved and resumed execution',
    'approvals.rejectedToast': 'Rejected tool invocation',
  },
}

export function translate(locale: Locale, key: string): string {
  return MESSAGES[locale]?.[key] ?? MESSAGES['zh-CN'][key] ?? key
}

export function useT() {
  const locale = useLocaleStore((s) => s.locale)
  return (key: string) => translate(locale, key)
}
