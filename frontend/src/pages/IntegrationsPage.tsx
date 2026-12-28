/**
 * 开放生态与外部事件触发设置页（044）：
 * 统一承载开放 API Keys、入站 Webhook 触发器、飞书/Slack 双向机器人与服务发布 / A2A 互通。
 */

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { fetchAgents, fetchGroups, fetchProjects } from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import { ApiKeysPanel } from '../components/integrations/ApiKeysPanel'
import { ImBotsPanel } from '../components/integrations/ImBotsPanel'
import { InboundWebhooksPanel } from '../components/integrations/InboundWebhooksPanel'
import { PublishedServicesPanel } from '../components/integrations/PublishedServicesPanel'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { SegmentedControl } from '../components/ui/Segmented'

type IntegrationTab = 'api-keys' | 'webhooks' | 'im-bots' | 'services'

const TAB_OPTIONS: { value: IntegrationTab; label: string }[] = [
  { value: 'api-keys', label: 'API Keys' },
  { value: 'webhooks', label: '入站触发器' },
  { value: 'im-bots', label: 'IM 双向机器人' },
  { value: 'services', label: '服务发布与 A2A' },
]

export function IntegrationsPage() {
  const [tab, setTab] = useState<IntegrationTab>('api-keys')

  const { data: agentsData } = useQuery({
    queryKey: dictKeys.activeAgents,
    queryFn: () => fetchAgents({ status: 'active', all: true }),
  })
  const { data: groupsData } = useQuery({
    queryKey: dictKeys.allGroups,
    queryFn: () => fetchGroups({ all: true }),
  })
  const { data: projectsData } = useQuery({
    queryKey: ['projects', 'options', 'mine'],
    queryFn: () => fetchProjects({ scope: 'mine' }),
  })

  const agents = (agentsData?.items ?? []).map((a) => ({ id: a.id, name: a.name }))
  const groups = (groupsData?.items ?? [])
    .filter((g) => g.status === 'active')
    .map((g) => ({ id: g.id, name: g.name }))
  const projects = (projectsData?.items ?? [])
    .filter((p) => p.status === 'active')
    .map((p) => ({ id: p.id, name: p.name }))

  return (
    <Page>
      <PageHeader
        title="开放生态与集成"
        description="签发作用域 API Key、配置签名校验入站 Webhook、接入飞书/Slack 双向卡片审批，并将 Agent/组发布为 OpenAI / A2A 标准服务。"
      />

      <div className="mb-5">
        <SegmentedControl
          ariaLabel="开放集成模块切换"
          options={TAB_OPTIONS}
          value={tab}
          onChange={setTab}
        />
      </div>

      {tab === 'api-keys' && <ApiKeysPanel />}
      {tab === 'webhooks' && (
        <InboundWebhooksPanel agents={agents} groups={groups} projects={projects} />
      )}
      {tab === 'im-bots' && <ImBotsPanel agents={agents} groups={groups} projects={projects} />}
      {tab === 'services' && (
        <PublishedServicesPanel agents={agents} groups={groups} projects={projects} />
      )}
    </Page>
  )
}
