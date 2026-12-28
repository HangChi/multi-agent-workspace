/**
 * 设置模块外壳：左侧分组二级导航 + 右侧内容。
 *
 * 按「个人与偏好 / 自动化与扩展 / 组织与安全」三层分组展示，
 * 让个人设置、工作流扩展与管理员治理边界清晰；窄屏退化为横向 chip 条。
 */

import { NavLink, Outlet, useLocation } from 'react-router-dom'

import { useAuth } from '../../hooks/useAuth'
import { useT } from '../../i18n'
import { useLocaleStore } from '../../stores/localeStore'
import { Icon } from '../ui/Icons'
import { cn } from '../ui/cn'
import {
  SETTINGS_NAV,
  activeSettingsItem,
  filterNav,
  groupSettingsNav,
  navDescription,
  navLabel,
  navShortLabel,
} from './nav'

export function SettingsLayout() {
  const { user } = useAuth()
  const role = user?.role
  const location = useLocation()
  const t = useT()
  const locale = useLocaleStore((s) => s.locale)
  const groups = groupSettingsNav(role, locale)
  const flatItems = filterNav(SETTINGS_NAV, role)
  const current = activeSettingsItem(location.pathname)
  const currentDesc = current ? navDescription(current, role, locale) : undefined

  return (
    <div className="flex flex-col gap-5 lg:flex-row lg:gap-8">
      <aside className="lg:w-56 lg:shrink-0">
        <div className="lg:sticky lg:top-[4.5rem]">
          {/* 桌面：按职能分组的竖向导航 */}
          <nav aria-label={t('settings.navAria')} className="hidden flex-col gap-4 lg:flex">
            {groups.map((group) => (
              <div key={group.key}>
                <p className="label-caps mb-1.5 px-2.5">{group.label}</p>
                <div className="flex flex-col gap-0.5">
                  {group.items.map((item) => (
                    <NavLink
                      key={item.to}
                      to={item.to}
                      className={({ isActive }) =>
                        cn(
                          'group relative flex items-center gap-2.5 rounded-lg px-2.5 py-[7px] transition-all duration-150',
                          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45 focus-visible:ring-offset-2',
                          isActive
                            ? 'bg-surface font-semibold text-ink ring-1 ring-inset ring-line'
                            : 'text-ink-muted hover:bg-ink/[0.04] hover:text-ink'
                        )
                      }
                    >
                      {({ isActive }) => (
                        <>
                          {isActive && (
                            <span
                              aria-hidden="true"
                              className="absolute inset-y-2 left-0 w-0.5 rounded-full bg-brand-600"
                            />
                          )}
                          <Icon
                            name={item.icon}
                            className={cn(
                              'h-4 w-4 shrink-0',
                              isActive ? 'text-ink' : 'text-ink-faint'
                            )}
                          />
                          <span className="min-w-0 truncate text-ui font-medium">
                            {navLabel(item, role, locale)}
                          </span>
                        </>
                      )}
                    </NavLink>
                  ))}
                </div>
              </div>
            ))}
          </nav>

          {/* 移动端：横向 chip 条，边缘渐隐提示可滑 */}
          <div className="relative lg:hidden">
            <nav
              aria-label={t('settings.mobileNavAria')}
              className="scrollbar-none -mx-4 flex gap-1.5 overflow-x-auto px-4 py-1 sm:-mx-6 sm:px-6"
            >
              {flatItems.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className={({ isActive }) =>
                    cn(
                      'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border px-3 text-ui font-medium transition-colors',
                      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45',
                      isActive
                        ? 'border-ink bg-ink text-on-ink'
                        : 'border-line bg-surface text-ink-soft'
                    )
                  }
                >
                  <Icon name={item.icon} className="h-3.5 w-3.5" />
                  {navShortLabel(item, role, locale)}
                </NavLink>
              ))}
            </nav>
            <div
              aria-hidden="true"
              className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-canvas to-transparent"
            />
          </div>

          {currentDesc && (
            <p className="mt-4 hidden rounded-lg border border-dashed border-line px-2.5 py-2 text-micro leading-relaxed text-ink-faint lg:block">
              {currentDesc}
            </p>
          )}
        </div>
      </aside>

      <div className="min-w-0 flex-1">
        <Outlet />
      </div>
    </div>
  )
}
