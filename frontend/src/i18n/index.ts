/** 轻量中/英文双语词典与 Hook（049 / 050，零外部重型依赖）。 */

import { useCallback } from 'react'

import { useLocaleStore, type Locale } from '../stores/localeStore'

export const LOCALE_MESSAGES: Record<Locale, Record<string, string>> = {
  'zh-CN': {
    // 品牌与通用角色
    'brand.name': 'Agent 工作台',
    'brand.eyebrow': '工作台',
    'role.admin': '管理员',
    'role.member': '成员',
    'role.viewer': '只读',
    'role.hint.admin': '可管理全部资源、查看审计日志、维护外部工具服务。',
    'role.hint.member': '可创建与管理自己的 Agent、需求、组与定时规则。',
    'role.hint.viewer': '只读账号：可浏览看板与运行结果，不能创建或修改。',

    // 通用高频动作
    'common.refresh': '刷新',
    'common.create': '新建',
    'common.save': '保存',
    'common.cancel': '取消',
    'common.delete': '删除',
    'common.back': '返回',
    'common.close': '关闭',
    'common.settings': '设置',
    'common.logout': '退出登录',

    // 顶栏与导航
    'topbar.mainNavAria': '主导航',
    'topbar.mobileNavAria': '主导航（移动端）',
    'topbar.openCommand': '打开命令面板',
    'topbar.searchPlaceholder': '搜索或跳转…',
    'topbar.userMenuAria': '个人菜单',

    'nav.board': '需求看板',
    'nav.board.short': '看板',
    'nav.dashboard': '仪表盘',
    'nav.agents': 'Agent 管理',
    'nav.agents.short': 'Agent',
    'nav.groups': 'Agent 组',
    'nav.groups.short': '组',
    'nav.projects': '项目管理',
    'nav.projects.short': '项目',

    // 设置分组与子导航
    'settings.navAria': '设置导航',
    'settings.mobileNavAria': '设置导航（移动端）',
    'settings.section.personal': '个人与偏好',
    'settings.section.workspace': '自动化与扩展',
    'settings.section.governance': '组织与安全',

    'settings.nav.general': '通用设置',
    'settings.nav.general.short': '通用',
    'settings.nav.general.desc': '外观主题、账号会话与系统基础信息',
    'settings.nav.notifications': '通知渠道',
    'settings.nav.notifications.short': '通知',
    'settings.nav.notifications.desc': '把站内通知接到企业微信、飞书机器人或内部网关',
    'settings.nav.schedules': '定时调度',
    'settings.nav.schedules.short': '调度',
    'settings.nav.schedules.desc': '按 Cron 周期自动创建需求或运行巡检心跳',
    'settings.nav.batches': '批量任务',
    'settings.nav.batches.short': '批处理',
    'settings.nav.batches.desc': '上传 CSV/Excel 按行并发派发 Agent 并汇总导出结果',
    'settings.nav.marketplace': '工具市场',
    'settings.nav.marketplace.short': '工具',
    'settings.nav.marketplace.desc': '浏览并安装已审核的第三方 MCP 工具',
    'settings.nav.integrations': '开放集成',
    'settings.nav.integrations.short': '集成',
    'settings.nav.integrations.desc':
      '管理开放 API Key、入站 Webhook 触发器、IM 双向机器人与 OpenAI/A2A 发布',
    'settings.nav.evals': '评测调优',
    'settings.nav.evals.short': '评测',
    'settings.nav.evals.desc': '管理回归测试集与断言规则，批量对比不同提示词/模型的效果与成本',
    'settings.nav.skills': '技能与扩展',
    'settings.nav.skills.short': '技能',
    'settings.nav.skills.desc': '上传 SKILL.md 渐进式技能包与声明式导入 OpenAPI / Swagger 工具集',
    'settings.nav.knowledge': '全局知识库',
    'settings.nav.knowledge.short': '知识库',
    'settings.nav.knowledge.desc':
      '持久化向量分块知识库、PDF/Docx/PPTX/Excel 上传、切片预览与召回命中测试',
    'settings.nav.invites': '邀请码申请',
    'settings.nav.invites.admin': '邀请与准入',
    'settings.nav.invites.short': '邀请',
    'settings.nav.invites.adminShort': '准入',
    'settings.nav.invites.desc': '提交邀请码申请，管理员批准后自动发码',
    'settings.nav.invites.adminDesc': '发放与吊销注册邀请码、查看部门名额并审批成员申请',
    'settings.nav.organization': '组织架构',
    'settings.nav.organization.short': '组织',
    'settings.nav.organization.desc': '查看部门树、部门负责人自治与跨部门派单审批',
    'settings.nav.organization.adminDesc': '维护部门树、负责人、治理模式、人员归属与跨部门派单审批',
    'settings.nav.admin': '安全与审计',
    'settings.nav.admin.short': '安全',
    'settings.nav.admin.desc': '全站操作审计日志、外部 MCP 管控与沙箱出站策略',

    // 命令面板
    'command.group.pages': '页面',
    'command.group.actions': '快速动作',
    'command.templates': 'Agent 模板库',
    'command.approvals': '移动审批收件箱',
    'command.placeholder': '输入页面、Agent、组、需求或动作…',

    // 认证与登录/注册
    'auth.shell.headline1': '需求进来，',
    'auth.shell.headline2': 'Agent 一步一步做完。',
    'auth.shell.subhead': '把需求卡拖给 Agent 或组，每一步推理、工具调用和成本都记录在案。',
    'auth.shell.runningTitle': '执行中的运行',
    'auth.shell.demoTag': '示例',
    'auth.login.title': '登录工作台',
    'auth.login.subtitle': '使用你的企业邮箱登录，继续管理需求与 Agent。',
    'auth.login.noAccount': '还没有账号？',
    'auth.login.toRegister': '使用邀请码注册',
    'auth.login.email': '邮箱',
    'auth.login.password': '密码',
    'auth.login.passwordPlaceholder': '请输入密码',
    'auth.login.showPassword': '显示密码',
    'auth.login.hidePassword': '隐藏密码',
    'auth.login.submit': '登录',
    'auth.login.submitting': '登录中…',
    'auth.login.orEnterprise': '或企业认证',
    'auth.login.ssoButton': '使用 {provider} 登录',
    'auth.login.ssoBusy': '正在验证企业身份…',
    'auth.login.errEmailRequired': '请输入邮箱',
    'auth.login.errEmailInvalid': '邮箱格式不正确',
    'auth.login.errPasswordRequired': '请输入密码',
    'auth.register.title': '创建账号',
    'auth.register.subtitle': '注册需要管理员发放的邀请码，开通后即可加入团队工作台。',
    'auth.register.hasAccount': '已有账号？',
    'auth.register.toLogin': '去登录',
    'auth.register.passwordPlaceholder': '至少 8 位，含字母与数字',
    'auth.register.inviteCode': '邀请码',
    'auth.register.inviteHint': '邀请码由管理员发放，请与发放内容保持一致',
    'auth.register.submit': '创建账号',
    'auth.register.submitting': '注册中…',
    'auth.register.notice': '注册即表示同意团队内部使用规范，账号仅限本人使用。',
    'auth.register.errPasswordRequired': '请设置密码',
    'auth.register.errPasswordMin': '密码至少 8 位',
    'auth.register.errPasswordMix': '密码需同时包含字母和数字',
    'auth.register.errInviteRequired': '请输入邀请码',
    'auth.register.strength.1': '偏弱',
    'auth.register.strength.2': '中等',
    'auth.register.strength.3': '较强',

    // 通用设置页
    'settings.general.title': '通用设置',
    'settings.general.desc': '管理界面外观偏好、当前登录会话与工作台基础信息。',
    'settings.appearance.title': '外观',
    'settings.appearance.desc':
      '右上角的按钮只在浅色 / 深色之间快速切换；三个选项（含跟随系统）在这里选。主题只影响界面呈现，不改动任何数据。',
    'settings.appearance.light': '浅色',
    'settings.appearance.lightHint': '雾面与墨色，日间默认',
    'settings.appearance.dark': '深色',
    'settings.appearance.darkHint': '深墨调度台，夜间护眼',
    'settings.appearance.system': '跟随系统',
    'settings.appearance.systemHint': '随系统外观自动切换',
    'settings.language.title': '界面语言',
    'settings.language.desc':
      '覆盖导航、认证、通用设置、移动审批与各主业务页壳层；用户自定义内容与部分专业细项表单保持原文。',
    'settings.account.title': '账号',
    'settings.account.desc': '当前会话与权限范围。',
    'settings.security.title': '账号安全 · 修改密码',
    'settings.security.desc':
      '密码需至少 8 位且同时包含字母与数字。修改成功后其他设备上的旧凭证将立即吊销，当前会话自动续接。',
    'settings.security.currentPassword': '当前密码',
    'settings.security.currentPlaceholder': '输入当前登录密码',
    'settings.security.newPassword': '新密码',
    'settings.security.confirmPassword': '确认新密码',
    'settings.security.confirmPlaceholder': '再次输入新密码',
    'settings.security.submit': '更新密码',
    'settings.system.title': '系统信息',

    // 移动审批收件箱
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

    // 各主业务页页头
    'page.dashboard.title': '仪表盘',
    'page.dashboard.desc': '工作负载与成本概览 · 每 {seconds}s 自动刷新',
    'page.projects.title': '项目管理',
    'page.projects.desc': '项目是需求的业务容器：建项目、给需求归类、按项目筛选看板。',
    'page.agents.title': 'Agent 管理',
    'page.agents.desc': '创建可执行的 Agent：提示词、模型、工具集与成本上限。',
    'page.agents.templatesDesc':
      '把调好的提示词、模型与工具配置沉淀成模板，支持一键创建、团队共享与 JSON 导入导出。',
    'page.groups.title': 'Agent 组管理',
    'page.groups.desc': '把多个 Agent 编成一组，按路由策略协调执行。',
    'page.templates.title': 'Agent 模板',
    'page.templates.desc':
      '把调好的配置沉淀成模板，创建 Agent 时一键复用。模板是快照——改模板不会改动已创建的 Agent。',
    'page.schedules.title': '定时调度',
    'page.schedules.desc':
      '按周期自动创建需求并分配执行。错过的时间点会记录为「已错过」，不会补跑。',
    'page.marketplace.title': '工具市场',
    'page.marketplace.desc': '浏览已审核、可安全安装的第三方 MCP 工具。',
    'page.integrations.title': '开放生态与集成',
    'page.integrations.desc':
      '签发作用域 API Key、配置签名校验入站 Webhook、接入飞书/Slack 双向卡片审批，并将 Agent/组发布为 OpenAI / A2A 标准服务。',
    'page.evals.title': '评测与调优（Evals）',
    'page.evals.desc':
      '管理回归测试集与确定性断言，批量对比不同提示词/模型的通过率、评分、耗时与成本。',
    'page.skills.title': '技能包与 OpenAPI 扩展',
    'page.skills.desc':
      '上传符合 SKILL.md 标准的渐进式 SOP 技能包，或粘贴 OpenAPI 3.x / Swagger 文档一键将内部 REST API 转为 Agent 工具。',
    'page.knowledge.title': '全局 RAG 知识库',
    'page.knowledge.desc':
      '基于 PostgreSQL 持久化分块与 pgvector / Reranker 混合检索；支持 PDF、Docx、PPTX、Markdown、Excel 上传与多项目/Agent 复用挂载。',
    'page.notifications.title': '通知渠道',
    'page.notifications.desc':
      '把站内通知接到企业 IM 机器人、邮件（SMTP）、短信（SMS）或内部 Webhook 网关。',
    'page.invites.title': '邀请码申请',
    'page.invites.adminTitle': '邀请与准入',
    'page.invites.desc': '需要给新同事开账号时在这里申请；管理员批准后邀请码会直接出现在记录里。',
    'page.invites.adminDesc': '统一管理注册邀请码发放、部门月度配额与成员发码申请审批。',
    'page.organization.title': '组织架构',
    'page.organization.desc':
      '部门树、部门负责人自治与跨部门派单治理：支持开放协同、跨部门负责人审批与严格部门隔离。',
    'page.admin.title': '安全与审计',

    // 051 代码审查、冲突预警与交互式制品预览
    'diff.conflictBanner': '文件冲突预警',
    'diff.addComment': '+ 批注',
    'diff.applyFollowup': '按批注让 Agent 续修',
    'artifact.timeline': '截图回放时间轴',
    'artifact.viewRender': '视图',
    'artifact.viewSource': '源码',

    // 052 反向 MCP、企微/钉钉 IM 与知识库同步源
    'integrations.tab.mcp': 'MCP 服务',
    'kb.tab.sync': '数据源同步',
    'kb.sync.triggerNow': '立即同步',

    // 053 确定性图节点、批量跑数与周期巡检心跳
    'page.batches.title': '批量任务运行器',
    'page.batches.desc':
      '上传 CSV / Excel 表格，按列名占位符批量并发派发给指定 Agent 或组，实时追踪进度并导出结果表。',

    // 054 提示词缓存、动态护栏、MFA 与数据保留归档
    'admin.tab.guardrails': '安全护栏',
    'admin.tab.retention': '合规与保留',
    'settings.mfa.title': '两步验证（TOTP MFA）',

    // 登录与设置补充（MFA / SSO / 改密反馈）
    'auth.login.ssoFailed': '单点登录失败：{desc}',
    'auth.login.ssoIncomplete': '单点登录未完成（{code}）',
    'auth.login.mfaLabel': '两步验证码（TOTP / 备用恢复码）',
    'auth.login.mfaPlaceholder': '输入 6 位动态口令或备用恢复码',
    'settings.security.errCurrentRequired': '请输入当前密码',
    'settings.security.errNewInvalid': '新密码至少 8 位且同时包含字母与数字',
    'settings.security.errSamePassword': '新密码不能与当前密码相同',
    'settings.security.errConfirmMismatch': '两次输入的新密码不一致',
    'settings.security.updatedTitle': '密码已更新',
    'settings.security.updatedDesc': '其他设备与浏览器的历史会话已立即失效',

    // 开放集成页签
    'integrations.aria': '开放集成模块切换',
    'integrations.tab.webhooks': '入站触发器',
    'integrations.tab.imBots': 'IM 双向机器人',
    'integrations.tab.services': '服务发布与 A2A',

    // 工具市场
    'marketplace.status.published': '已发布',
    'marketplace.status.pending_review': '审核中',
    'marketplace.status.paused': '已暂停',
    'marketplace.status.rejected': '未通过',
    'marketplace.status.revoked': '已下架',
    'marketplace.installedTitle': '工具已安装',
    'marketplace.installedDesc': '安装后可到 Agent 编辑页授权给具体 Agent',
    'marketplace.installFailed': '安装失败',
    'marketplace.totalPrefix': '共',
    'marketplace.totalSuffix': '个工具',
    'marketplace.searchAria': '搜索工具市场',
    'marketplace.searchPlaceholder': '搜索工具、服务器或描述',
    'marketplace.categoryAria': '按分类筛选',
    'marketplace.categoryPlaceholder': '分类',
    'marketplace.capabilityAria': '按权限筛选',
    'marketplace.capabilityPlaceholder': '权限',
    'marketplace.filter': '筛选',
    'marketplace.clear': '清除',
    'marketplace.loadError': '工具市场加载失败，请稍后重试。',
    'marketplace.installationsError':
      '安装状态加载失败，工具可能显示为未安装——请以 Agent 编辑页的授权列表为准',
    'marketplace.emptyFilteredTitle': '没有匹配的工具',
    'marketplace.emptyTitle': '市场上还没有发布的工具',
    'marketplace.emptyFilteredDesc': '尝试更换关键词，或清除筛选条件看看全部工具。',
    'marketplace.emptyAdminDesc':
      '可在「安全与审计 → 外部 MCP 管控」里审核并发布可安装的 MCP 工具。',
    'marketplace.emptyMemberDesc': '管理员审核发布后，可安装的第三方 MCP 工具会显示在这里。',
    'marketplace.clearFilters': '清除筛选条件',
    'marketplace.gotoMcpAdmin': '前往外部 MCP 管控',
    'marketplace.validatedAt': ' · 验证于 {date}',
    'marketplace.installed': '已安装',
    'marketplace.installing': '安装中…',
    'marketplace.install': '安装',

    // 仪表盘
    'dashboard.trend.title': '近 7 日成本趋势',
    'dashboard.trend.desc': '合计 {total} · 日均 {avg}',
    'dashboard.trend.unit': '单位：元',
    'dashboard.trend.caption': '近 7 日每日成本（元）',
    'dashboard.trend.today': '今天',
    'dashboard.quota.used': '已用',
    'dashboard.cost.title': '今日成本',
    'dashboard.cost.monthlyQuota': '本月配额 {amount}',
    'dashboard.cost.noYesterday': '暂无昨日数据',
    'dashboard.cost.vsYesterday': ' 较昨日',
    'dashboard.cost.remaining': '剩余配额 {amount}',
    'dashboard.cost.limit': '额度 ¥{amount}',
    'dashboard.cost.cacheHit': '近 7 日缓存命中 {rate}%',
    'dashboard.cost.cacheSaved': '节省 {amount}',
    'dashboard.cost.nearLimit': '配额即将用尽，请联系管理员调整',
    'dashboard.health.title': '今日健康度',
    'dashboard.health.desc': '今天结束的运行里，成功占多少',
    'dashboard.health.noData': '暂无数据',
    'dashboard.health.healthy': '健康',
    'dashboard.health.attention': '需关注',
    'dashboard.health.emptyToday': '今天还没有结束的运行',
    'dashboard.health.summary': '成功 {completed} · 失败 {failed}',
    'dashboard.health.rate7d': '近 7 日成功率',
    'dashboard.loadError': '统计加载失败',
    'dashboard.stat.running': '执行中',
    'dashboard.stat.runningSub': 'Agent 正在处理的任务',
    'dashboard.stat.activeBadge': '运行中',
    'dashboard.stat.idleBadge': '空闲',
    'dashboard.stat.queued': '排队中',
    'dashboard.stat.queuedSub': '等待 Worker 领取',
    'dashboard.stat.completedToday': '今日完成',
    'dashboard.stat.failedToday': '今日失败 {count}',
    'dashboard.stat.rateFormula': '完成 /（完成 + 失败）',
    'dashboard.stat.noRuns7d': '近 7 日暂无结束的运行',
  },
  'en-US': {
    // Brand & Roles
    'brand.name': 'Agent Workbench',
    'brand.eyebrow': 'Workbench',
    'role.admin': 'Admin',
    'role.member': 'Member',
    'role.viewer': 'Viewer',
    'role.hint.admin': 'Full access to resources, audit logs, and external tool governance.',
    'role.hint.member': 'Create and manage your own agents, requests, groups, and schedules.',
    'role.hint.viewer': 'Read-only access to shared boards and runs.',

    // Common Actions
    'common.refresh': 'Refresh',
    'common.create': 'New',
    'common.save': 'Save',
    'common.cancel': 'Cancel',
    'common.delete': 'Delete',
    'common.back': 'Back',
    'common.close': 'Close',
    'common.settings': 'Settings',
    'common.logout': 'Sign Out',

    // Topbar & Main Nav
    'topbar.mainNavAria': 'Main navigation',
    'topbar.mobileNavAria': 'Main navigation (mobile)',
    'topbar.openCommand': 'Open command palette',
    'topbar.searchPlaceholder': 'Search or jump…',
    'topbar.userMenuAria': 'User menu',

    'nav.board': 'Request Board',
    'nav.board.short': 'Board',
    'nav.dashboard': 'Dashboard',
    'nav.agents': 'Agents',
    'nav.agents.short': 'Agents',
    'nav.groups': 'Agent Groups',
    'nav.groups.short': 'Groups',
    'nav.projects': 'Projects',
    'nav.projects.short': 'Projects',

    // Settings Sections & Nav
    'settings.navAria': 'Settings navigation',
    'settings.mobileNavAria': 'Settings navigation (mobile)',
    'settings.section.personal': 'Personal & Preferences',
    'settings.section.workspace': 'Automation & Extensions',
    'settings.section.governance': 'Organization & Security',

    'settings.nav.general': 'General Settings',
    'settings.nav.general.short': 'General',
    'settings.nav.general.desc': 'Appearance, account session, and system info',
    'settings.nav.notifications': 'Notification Channels',
    'settings.nav.notifications.short': 'Notifications',
    'settings.nav.notifications.desc': 'Route workspace alerts to IM bots, email, SMS, or webhooks',
    'settings.nav.schedules': 'Schedules',
    'settings.nav.schedules.short': 'Schedules',
    'settings.nav.schedules.desc':
      'Automatically create requests or run zero-cost heartbeat checks on cron schedules',
    'settings.nav.batches': 'Batch Runner',
    'settings.nav.batches.short': 'Batches',
    'settings.nav.batches.desc':
      'Upload CSV/Excel tables to run concurrent agent jobs per row and export results',
    'settings.nav.marketplace': 'Tool Marketplace',
    'settings.nav.marketplace.short': 'Marketplace',
    'settings.nav.marketplace.desc': 'Browse and install approved external MCP tools',
    'settings.nav.integrations': 'Open Integrations',
    'settings.nav.integrations.short': 'Integrations',
    'settings.nav.integrations.desc':
      'Manage API keys, inbound webhooks, IM approval bots, and OpenAI/A2A endpoints',
    'settings.nav.evals': 'Evals & Tuning',
    'settings.nav.evals.short': 'Evals',
    'settings.nav.evals.desc':
      'Manage regression datasets and compare prompt/model pass rates, latency, and cost',
    'settings.nav.skills': 'Skills & OpenAPI',
    'settings.nav.skills.short': 'Skills',
    'settings.nav.skills.desc':
      'Upload progressive SKILL.md packages and import OpenAPI / Swagger toolsets',
    'settings.nav.knowledge': 'Knowledge Bases',
    'settings.nav.knowledge.short': 'Knowledge',
    'settings.nav.knowledge.desc':
      'Persistent vector-chunked knowledge bases with PDF/Docx/PPTX/Excel upload and hit testing',
    'settings.nav.invites': 'Invite Requests',
    'settings.nav.invites.admin': 'Invites & Access',
    'settings.nav.invites.short': 'Invites',
    'settings.nav.invites.adminShort': 'Access',
    'settings.nav.invites.desc': 'Request invite codes for teammates with admin approval',
    'settings.nav.invites.adminDesc':
      'Issue or revoke invite codes, manage department quotas, and review requests',
    'settings.nav.organization': 'Organization',
    'settings.nav.organization.short': 'Organization',
    'settings.nav.organization.desc':
      'Department tree, manager autonomy, and cross-department dispatch approvals',
    'settings.nav.organization.adminDesc':
      'Manage department tree, managers, isolation modes, memberships, and approvals',
    'settings.nav.admin': 'Security & Audit',
    'settings.nav.admin.short': 'Security',
    'settings.nav.admin.desc': 'Audit logs, user quotas, MCP governance, and sandbox egress policy',

    // Command Palette
    'command.group.pages': 'Pages',
    'command.group.actions': 'Quick Actions',
    'command.templates': 'Agent Templates',
    'command.approvals': 'Mobile Approval Inbox',
    'command.placeholder': 'Search pages, agents, groups, requests, or actions…',

    // Auth & Login/Register
    'auth.shell.headline1': 'Requests arrive,',
    'auth.shell.headline2': 'Agents deliver step by step.',
    'auth.shell.subhead':
      'Drag request cards onto an agent or group—every reasoning step, tool call, and cent is tracked.',
    'auth.shell.runningTitle': 'Active Runs',
    'auth.shell.demoTag': 'Demo',
    'auth.login.title': 'Sign in to Workspace',
    'auth.login.subtitle': 'Sign in with your work email to manage requests and agents.',
    'auth.login.noAccount': "Don't have an account?",
    'auth.login.toRegister': 'Register with invite code',
    'auth.login.email': 'Email',
    'auth.login.password': 'Password',
    'auth.login.passwordPlaceholder': 'Enter your password',
    'auth.login.showPassword': 'Show password',
    'auth.login.hidePassword': 'Hide password',
    'auth.login.submit': 'Sign in',
    'auth.login.submitting': 'Signing in…',
    'auth.login.orEnterprise': 'or Enterprise SSO',
    'auth.login.ssoButton': 'Sign in with {provider}',
    'auth.login.ssoBusy': 'Verifying enterprise identity…',
    'auth.login.errEmailRequired': 'Please enter your email',
    'auth.login.errEmailInvalid': 'Invalid email address',
    'auth.login.errPasswordRequired': 'Please enter your password',
    'auth.register.title': 'Create Account',
    'auth.register.subtitle': 'An admin-issued invite code is required to join the team workspace.',
    'auth.register.hasAccount': 'Already have an account?',
    'auth.register.toLogin': 'Sign in',
    'auth.register.passwordPlaceholder': 'At least 8 characters with letters and digits',
    'auth.register.inviteCode': 'Invite Code',
    'auth.register.inviteHint': 'Enter the invite code exactly as provided by your administrator',
    'auth.register.submit': 'Create Account',
    'auth.register.submitting': 'Creating account…',
    'auth.register.notice':
      'By registering, you agree to internal workspace policies. Accounts are personal.',
    'auth.register.errPasswordRequired': 'Please set a password',
    'auth.register.errPasswordMin': 'Password must be at least 8 characters',
    'auth.register.errPasswordMix': 'Password must include both letters and digits',
    'auth.register.errInviteRequired': 'Please enter an invite code',
    'auth.register.strength.1': 'Weak',
    'auth.register.strength.2': 'Medium',
    'auth.register.strength.3': 'Strong',

    // General Settings
    'settings.general.title': 'General Settings',
    'settings.general.desc': 'Manage appearance preferences, current session, and system info.',
    'settings.appearance.title': 'Appearance',
    'settings.appearance.desc':
      'Quick toggle in the header switches Light/Dark; select all three modes (including System) here. Theme affects display only.',
    'settings.appearance.light': 'Light',
    'settings.appearance.lightHint': 'Crisp daytime default',
    'settings.appearance.dark': 'Dark',
    'settings.appearance.darkHint': 'Deep slate console for low light',
    'settings.appearance.system': 'System',
    'settings.appearance.systemHint': 'Follow OS appearance automatically',
    'settings.language.title': 'Interface Language',
    'settings.language.desc':
      'Covers navigation, authentication, preferences, mobile approvals, and primary page shells; custom data and specialized forms stay in original text.',
    'settings.account.title': 'Account',
    'settings.account.desc': 'Active session and role permissions.',
    'settings.security.title': 'Account Security · Change Password',
    'settings.security.desc':
      'Password requires at least 8 characters with letters and digits. Updating immediately revokes sessions on other devices.',
    'settings.security.currentPassword': 'Current Password',
    'settings.security.currentPlaceholder': 'Enter current password',
    'settings.security.newPassword': 'New Password',
    'settings.security.confirmPassword': 'Confirm New Password',
    'settings.security.confirmPlaceholder': 'Re-enter new password',
    'settings.security.submit': 'Update Password',
    'settings.system.title': 'System Information',

    // Mobile Approval Inbox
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

    // Primary Page Headers
    'page.dashboard.title': 'Dashboard',
    'page.dashboard.desc': 'Workload & cost overview · auto-refreshes every {seconds}s',
    'page.projects.title': 'Projects',
    'page.projects.desc':
      'Organize requests into shared business containers, schedules, and filtered board views.',
    'page.agents.title': 'Agents',
    'page.agents.desc': 'Configure executable agents with prompts, models, tools, and cost caps.',
    'page.agents.templatesDesc':
      'Capture reusable prompt, model, and tool presets for one-click creation and team sharing.',
    'page.groups.title': 'Agent Groups',
    'page.groups.desc': 'Combine multiple agents and coordinate execution with routing strategies.',
    'page.templates.title': 'Agent Templates',
    'page.templates.desc':
      'Save tuned agent configurations as reusable snapshots without modifying existing agents.',
    'page.schedules.title': 'Schedules',
    'page.schedules.desc':
      'Automatically create and dispatch requests on cron schedules. Missed runs are logged without backfill.',
    'page.marketplace.title': 'Tool Marketplace',
    'page.marketplace.desc': 'Browse and install approved third-party MCP tools.',
    'page.integrations.title': 'Open Ecosystem & Integrations',
    'page.integrations.desc':
      'Issue scoped API keys, configure signed inbound webhooks, connect IM approval bots, and publish OpenAI / A2A endpoints.',
    'page.evals.title': 'Evals & Tuning',
    'page.evals.desc':
      'Manage regression datasets and assertions to compare prompt/model pass rates, latency, and cost.',
    'page.skills.title': 'Skills & OpenAPI Extensions',
    'page.skills.desc':
      'Upload progressive SKILL.md SOP bundles or import OpenAPI 3.x / Swagger specs as agent tools.',
    'page.knowledge.title': 'Global RAG Knowledge Bases',
    'page.knowledge.desc':
      'PostgreSQL persistent chunks with pgvector & reranker hybrid retrieval; upload PDF, Docx, PPTX, Markdown, or Excel and mount across projects or agents.',
    'page.notifications.title': 'Notification Channels',
    'page.notifications.desc':
      'Deliver workspace events to IM bots, SMTP email, SMS gateways, or custom webhooks.',
    'page.invites.title': 'Invite Requests',
    'page.invites.adminTitle': 'Invites & Access',
    'page.invites.desc':
      'Request invite codes for new teammates; approved codes appear directly in your history.',
    'page.invites.adminDesc':
      'Manage invite code issuance, monthly department quotas, and member invite approvals.',
    'page.organization.title': 'Organization',
    'page.organization.desc':
      'Department hierarchy, manager autonomy, and cross-department dispatch governance.',
    'page.admin.title': 'Security & Audit',

    // 051 Diff Review, Conflict Detection & Interactive Previews
    'diff.conflictBanner': 'File Conflict Warning',
    'diff.addComment': '+ Comment',
    'diff.applyFollowup': 'Fix with Agent',
    'artifact.timeline': 'Screenshot Timeline',
    'artifact.viewRender': 'Preview',
    'artifact.viewSource': 'Source',

    // 052 Workbench MCP, WeCom/DingTalk IM & KB Sync
    'integrations.tab.mcp': 'MCP Server',
    'kb.tab.sync': 'Sync Sources',
    'kb.sync.triggerNow': 'Sync Now',

    // 053 Deterministic Graph Nodes, Batch Runner & Heartbeat
    'page.batches.title': 'Batch Runner',
    'page.batches.desc':
      'Upload CSV or Excel sheets, interpolate row columns into prompts, dispatch concurrently within quota, and export results.',

    // 054 Prompt Caching, Dynamic Guardrails, MFA & Data Retention
    'admin.tab.guardrails': 'Guardrails',
    'admin.tab.retention': 'Retention & Compliance',
    'settings.mfa.title': 'Two-Factor Auth (TOTP MFA)',

    // Auth & Settings Extensions (MFA / SSO / Password feedback)
    'auth.login.ssoFailed': 'SSO sign-in failed: {desc}',
    'auth.login.ssoIncomplete': 'SSO sign-in incomplete ({code})',
    'auth.login.mfaLabel': 'Two-Factor Code (TOTP / Backup Code)',
    'auth.login.mfaPlaceholder': 'Enter 6-digit code or backup code',
    'settings.security.errCurrentRequired': 'Please enter your current password',
    'settings.security.errNewInvalid':
      'New password must be at least 8 characters with letters and digits',
    'settings.security.errSamePassword': 'New password must differ from current password',
    'settings.security.errConfirmMismatch': 'Passwords do not match',
    'settings.security.updatedTitle': 'Password Updated',
    'settings.security.updatedDesc': 'Sessions on other devices have been revoked immediately',

    // Open Integrations Tabs
    'integrations.aria': 'Open integrations tabs',
    'integrations.tab.webhooks': 'Inbound Webhooks',
    'integrations.tab.imBots': 'IM Approval Bots',
    'integrations.tab.services': 'Published & A2A',

    // Tool Marketplace
    'marketplace.status.published': 'Published',
    'marketplace.status.pending_review': 'In Review',
    'marketplace.status.paused': 'Paused',
    'marketplace.status.rejected': 'Rejected',
    'marketplace.status.revoked': 'Revoked',
    'marketplace.installedTitle': 'Tool Installed',
    'marketplace.installedDesc': 'Grant this tool to specific agents in the Agent editor',
    'marketplace.installFailed': 'Installation failed',
    'marketplace.totalPrefix': 'Total',
    'marketplace.totalSuffix': 'tools',
    'marketplace.searchAria': 'Search tool marketplace',
    'marketplace.searchPlaceholder': 'Search tools, servers, or descriptions',
    'marketplace.categoryAria': 'Filter by category',
    'marketplace.categoryPlaceholder': 'Category',
    'marketplace.capabilityAria': 'Filter by permission',
    'marketplace.capabilityPlaceholder': 'Permission',
    'marketplace.filter': 'Filter',
    'marketplace.clear': 'Clear',
    'marketplace.loadError': 'Failed to load tool marketplace. Please try again later.',
    'marketplace.installationsError':
      'Failed to load installation status; check agent grants for authoritative state',
    'marketplace.emptyFilteredTitle': 'No matching tools',
    'marketplace.emptyTitle': 'No published tools yet',
    'marketplace.emptyFilteredDesc': 'Try different keywords or clear filters to browse all tools.',
    'marketplace.emptyAdminDesc':
      'Approve and publish installable MCP tools under Security & Audit -> External MCP.',
    'marketplace.emptyMemberDesc':
      'Approved third-party MCP tools will appear here once published by an administrator.',
    'marketplace.clearFilters': 'Clear filters',
    'marketplace.gotoMcpAdmin': 'Open External MCP Admin',
    'marketplace.validatedAt': ' · Verified {date}',
    'marketplace.installed': 'Installed',
    'marketplace.installing': 'Installing…',
    'marketplace.install': 'Install',

    // Dashboard
    'dashboard.trend.title': '7-Day Cost Trend',
    'dashboard.trend.desc': 'Total {total} · Daily avg {avg}',
    'dashboard.trend.unit': 'Unit: CNY',
    'dashboard.trend.caption': 'Daily cost over the last 7 days (CNY)',
    'dashboard.trend.today': 'Today',
    'dashboard.quota.used': 'Used',
    'dashboard.cost.title': "Today's Cost",
    'dashboard.cost.monthlyQuota': 'Monthly quota {amount}',
    'dashboard.cost.noYesterday': 'No data for yesterday',
    'dashboard.cost.vsYesterday': ' vs yesterday',
    'dashboard.cost.remaining': 'Remaining {amount}',
    'dashboard.cost.limit': 'Cap ¥{amount}',
    'dashboard.cost.cacheHit': '7d cache hit {rate}%',
    'dashboard.cost.cacheSaved': 'Saved {amount}',
    'dashboard.cost.nearLimit': 'Quota nearly exhausted; contact an administrator',
    'dashboard.health.title': "Today's Health",
    'dashboard.health.desc': 'Share of completed runs among runs finished today',
    'dashboard.health.noData': 'No data',
    'dashboard.health.healthy': 'Healthy',
    'dashboard.health.attention': 'Needs attention',
    'dashboard.health.emptyToday': 'No finished runs today yet',
    'dashboard.health.summary': 'Succeeded {completed} · Failed {failed}',
    'dashboard.health.rate7d': '7-Day Success Rate',
    'dashboard.loadError': 'Failed to load statistics',
    'dashboard.stat.running': 'Running',
    'dashboard.stat.runningSub': 'Tasks currently processed by agents',
    'dashboard.stat.activeBadge': 'Active',
    'dashboard.stat.idleBadge': 'Idle',
    'dashboard.stat.queued': 'Queued',
    'dashboard.stat.queuedSub': 'Waiting for worker pickup',
    'dashboard.stat.completedToday': 'Completed Today',
    'dashboard.stat.failedToday': 'Failed today: {count}',
    'dashboard.stat.rateFormula': 'Completed / (Completed + Failed)',
    'dashboard.stat.noRuns7d': 'No finished runs in the last 7 days',
  },
}

function interpolate(template: string, params?: Record<string, string | number>): string {
  if (!params) return template
  return template.replace(/\{(\w+)\}/g, (_, k: string) =>
    params[k] !== undefined ? String(params[k]) : `{${k}}`
  )
}

function humanizeMissingKey(key: string): string {
  const leaf = key.split('.').pop() || key
  return leaf.replace(/[_-]+/g, ' ').trim() || '—'
}

export function translate(
  locale: Locale,
  key: string,
  params?: Record<string, string | number>,
  fallback?: string
): string {
  const raw =
    LOCALE_MESSAGES[locale]?.[key] ??
    LOCALE_MESSAGES['zh-CN']?.[key] ??
    fallback ??
    humanizeMissingKey(key)
  return interpolate(raw, params)
}

export function useT() {
  const locale = useLocaleStore((s) => s.locale)
  return useCallback(
    (key: string, params?: Record<string, string | number>, fallback?: string) =>
      translate(locale, key, params, fallback),
    [locale]
  )
}
