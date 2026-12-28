/** 轻量国际化状态管理（049）：支持简体中文与英文实时切换并持久化至 localStorage。 */

import { create } from 'zustand'

export type Locale = 'zh-CN' | 'en-US'

const STORAGE_KEY = 'aw_locale'

function loadInitialLocale(): Locale {
  let initial: Locale = 'zh-CN'
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY)
    if (saved === 'en-US' || saved === 'zh-CN') initial = saved
    document.documentElement.lang = initial
  } catch {
    /* ignore storage errors */
  }
  return initial
}

interface LocaleState {
  locale: Locale
  setLocale: (locale: Locale) => void
}

export const useLocaleStore = create<LocaleState>((set) => ({
  locale: loadInitialLocale(),
  setLocale: (locale) => {
    try {
      window.localStorage.setItem(STORAGE_KEY, locale)
      document.documentElement.lang = locale
    } catch {
      /* ignore */
    }
    set({ locale })
  },
}))
