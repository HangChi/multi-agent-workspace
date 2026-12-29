/**
 * 工具市场（003）：面向成员的可安装 MCP 工具列表。
 *
 * 细节：
 * - 状态徽章由 listing.status 派生（此前硬编码「已发布」，paused/revoked
 *   也会显示成已发布——徽章撒谎比没有徽章更糟）；
 * - 安装状态查询失败时降级显示「安装状态未知」，而不是把未安装当已安装；
 * - 安装动作有明确成败反馈（此前完全静默）；
 * - 卡片信息对齐主流市场（VS Code Extensions / npm）：名称 + 版本 +
 *   发布者（服务器）+ 权限标签 + 稳定名；宽屏三列。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  fetchMarketplaceInstallations,
  fetchMarketplaceTools,
  installMarketplaceTool,
} from '../api/endpoints'
import type { MarketplaceListing } from '../api/endpoints'
import { extractError } from '../api/client'
import { useAuth } from '../hooks/useAuth'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Icon } from '../components/ui/Icons'
import { Input } from '../components/ui/Field'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { CardSkeleton } from '../components/ui/Skeleton'
import { useToast } from '../components/ui/useToast'

const STATUS_META: Record<
  MarketplaceListing['status'],
  { labelKey: string; tone: 'emerald' | 'amber' | 'rose' | 'slate' }
> = {
  published: { labelKey: 'marketplace.status.published', tone: 'emerald' },
  pending_review: { labelKey: 'marketplace.status.pending_review', tone: 'amber' },
  paused: { labelKey: 'marketplace.status.paused', tone: 'slate' },
  rejected: { labelKey: 'marketplace.status.rejected', tone: 'rose' },
  revoked: { labelKey: 'marketplace.status.revoked', tone: 'rose' },
}

export function MarketplacePage() {
  const t = useT()
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const isViewer = user?.role === 'viewer'
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [capability, setCapability] = useState('')
  const [applied, setApplied] = useState({ q: '', category: '', capability: '' })
  const queryClient = useQueryClient()
  const toast = useToast()
  /** 是否处于筛选状态：决定空态文案与「清除」按钮是否出现 */
  const hasFilters = applied.q !== '' || applied.category !== '' || applied.capability !== ''

  const { data: installations, isError: installationsError } = useQuery({
    queryKey: ['marketplace-installations'],
    queryFn: fetchMarketplaceInstallations,
    enabled: !isViewer,
  })
  const install = useMutation({
    mutationFn: (listingId: string) => installMarketplaceTool(listingId, 'pinned'),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['marketplace-installations'] })
      toast.success(t('marketplace.installedTitle'), t('marketplace.installedDesc'))
    },
    onError: (err) => toast.error(t('marketplace.installFailed'), extractError(err)),
  })

  // 安装状态未知（查询失败）时不能把「未安装」当结论——按钮会误导用户
  const installedListingIds = installationsError
    ? null
    : new Set(
        (installations?.items ?? [])
          .filter((item) => item.status === 'installed')
          .map((item) => item.listing_id)
      )

  const { data, isLoading, isError } = useQuery({
    queryKey: ['marketplace-tools', applied],
    queryFn: () =>
      fetchMarketplaceTools({
        q: applied.q || undefined,
        category: applied.category || undefined,
        capability: applied.capability || undefined,
      }),
  })

  const clearFilters = () => {
    setQuery('')
    setCategory('')
    setCapability('')
    setApplied({ q: '', category: '', capability: '' })
  }

  const items = data?.items ?? []

  return (
    <Page>
      <PageHeader
        title={t('page.marketplace.title')}
        description={t('page.marketplace.desc')}
        icon={<Icon name="plug" />}
        actions={
          items.length > 0 && (
            <p className="text-micro text-ink-faint">
              {t('marketplace.totalPrefix')}{' '}
              <span className="font-medium text-ink-soft">{data?.total ?? items.length}</span>{' '}
              {t('marketplace.totalSuffix')}
            </p>
          )
        }
      />
      <Card padding="md">
        <form
          className="grid gap-2 sm:grid-cols-[1fr_9rem_9rem_auto]"
          onSubmit={(event) => {
            event.preventDefault()
            setApplied({
              q: query.trim(),
              category: category.trim(),
              capability: capability.trim(),
            })
          }}
        >
          <Input
            aria-label={t('marketplace.searchAria')}
            placeholder={t('marketplace.searchPlaceholder')}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            wrapperClassName="min-w-0"
            leftIcon="search"
          />
          <Input
            aria-label={t('marketplace.categoryAria')}
            placeholder={t('marketplace.categoryPlaceholder')}
            value={category}
            onChange={(event) => setCategory(event.target.value)}
            wrapperClassName="min-w-0"
          />
          <Input
            aria-label={t('marketplace.capabilityAria')}
            placeholder={t('marketplace.capabilityPlaceholder')}
            value={capability}
            onChange={(event) => setCapability(event.target.value)}
            wrapperClassName="min-w-0"
          />
          <div className="flex items-center gap-2">
            <Button type="submit" variant="primary" leftIcon="search" loading={isLoading}>
              {t('marketplace.filter')}
            </Button>
            {hasFilters && (
              <Button type="button" variant="ghost" leftIcon="x" onClick={clearFilters}>
                {t('marketplace.clear')}
              </Button>
            )}
          </div>
        </form>
      </Card>
      {isError && <ErrorBanner error={t('marketplace.loadError')} />}
      {installationsError && <ErrorBanner error={t('marketplace.installationsError')} />}
      {isLoading ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          <CardSkeleton />
          <CardSkeleton />
          <CardSkeleton />
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={hasFilters ? 'search' : 'plug'}
          title={hasFilters ? t('marketplace.emptyFilteredTitle') : t('marketplace.emptyTitle')}
          description={
            hasFilters
              ? t('marketplace.emptyFilteredDesc')
              : isAdmin
                ? t('marketplace.emptyAdminDesc')
                : t('marketplace.emptyMemberDesc')
          }
          action={
            hasFilters ? (
              <Button variant="secondary" leftIcon="refresh" onClick={clearFilters}>
                {t('marketplace.clearFilters')}
              </Button>
            ) : isAdmin ? (
              // Button as=link：跳转型操作用 Link 语义，不再 <a><button> 嵌套
              <Button as="link" to="/settings/admin?tab=mcp" variant="secondary" leftIcon="shield">
                {t('marketplace.gotoMcpAdmin')}
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {items.map((listing) => {
            const statusMeta = STATUS_META[listing.status]
            const status = statusMeta
              ? { label: t(statusMeta.labelKey), tone: statusMeta.tone }
              : { label: listing.status, tone: 'slate' as const }
            const installed = installedListingIds?.has(listing.listing_id) ?? false
            return (
              <Card key={listing.listing_id} className="flex flex-col gap-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <h2 className="truncate text-body font-semibold text-ink">
                      {listing.display_name}
                    </h2>
                    <p className="mt-1 text-xs text-ink-muted">
                      {listing.server_name} · v{listing.version}
                      {listing.validated_at
                        ? t('marketplace.validatedAt', {
                            date: new Date(listing.validated_at).toLocaleDateString('zh-CN'),
                          })
                        : ''}
                    </p>
                  </div>
                  <Badge tone={status.tone} dot>
                    {status.label}
                  </Badge>
                </div>
                <p className="min-h-10 text-sm leading-relaxed text-ink-soft">
                  {listing.description}
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {listing.permissions.map((permission) => (
                    <Badge key={permission} tone="sky">
                      {permission}
                    </Badge>
                  ))}
                </div>
                <div className="mt-auto flex items-center justify-between border-t border-line-subtle pt-3 text-xs text-ink-faint">
                  <span className="font-mono">{listing.stable_name}</span>
                  {!isViewer && (
                    <Button
                      size="sm"
                      variant={installed ? 'secondary' : 'primary'}
                      // 只禁当前卡片：此前任一安装中禁用全部卡片
                      disabled={
                        installed || (install.isPending && install.variables === listing.listing_id)
                      }
                      loading={install.isPending && install.variables === listing.listing_id}
                      onClick={() => install.mutate(listing.listing_id)}
                    >
                      {installed
                        ? t('marketplace.installed')
                        : install.isPending && install.variables === listing.listing_id
                          ? t('marketplace.installing')
                          : t('marketplace.install')}
                    </Button>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}
    </Page>
  )
}
