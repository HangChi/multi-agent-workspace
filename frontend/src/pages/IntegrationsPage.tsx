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
import { McpServerPanel } from '../components/integrations/McpServerPanel'
import { PublishedServicesPanel } from '../components/integrations/PublishedServicesPanel'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { SegmentedControl } from '../components/ui/Segmented'
import { useT } from '../i18n'

type IntegrationTab = 'api-keys' | 'webhooks' | 'im-bots' | 'services' | 'mcp-server'

export function IntegrationsPage() {
  const t = useT()
  const [tab, setTab] = useState<IntegrationTab>('api-keys')

  const tabOptions: { value: IntegrationTab; label: string }[] = [
    { value: 'api-keys', label: 'API Keys' },
    { value: 'webhooks', label: t('integrations.tab.webhooks') },
    { value: 'im-bots', label: t('integrations.tab.imBots') },
    { value: 'services', label: t('integrations.tab.services') },
    { value: 'mcp-server', label: t('integrations.tab.mcp') },
  ]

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
      <PageHeader title={t('page.integrations.title')} description={t('page.integrations.desc')} />

      <div className="mb-5">
        <SegmentedControl
          ariaLabel={t('integrations.aria')}
          options={tabOptions}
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
      {tab === 'mcp-server' && <McpServerPanel />}
    </Page>
  )
}
