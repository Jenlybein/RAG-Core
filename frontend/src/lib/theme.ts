/**
 * 主题三态：跟随系统 / 浅 / 深。
 */

export type ThemeMode = 'auto' | 'light' | 'dark'
export type ResolvedTheme = 'light' | 'dark'

export const THEME_STORAGE_KEY = 'rag-console.theme'

const MODES: readonly ThemeMode[] = ['auto', 'light', 'dark']

let transitionTimer: number | null = null

export function readMode(): ThemeMode {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    return raw !== null && (MODES as readonly string[]).includes(raw) ? (raw as ThemeMode) : 'auto'
  } catch {
    return 'auto'
  }
}

export function resolveTheme(mode: ThemeMode, systemPrefersDark: boolean): ResolvedTheme {
  if (mode === 'dark') return 'dark'
  if (mode === 'light') return 'light'
  return systemPrefersDark ? 'dark' : 'light'
}

function systemPrefersDark(): boolean {
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false
}

function prefersReducedMotion(): boolean {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
}

export function applyTheme(mode: ThemeMode, smooth = false): ResolvedTheme {
  const actual = resolveTheme(mode, systemPrefersDark())
  const root = document.documentElement

  if (smooth && typeof window !== 'undefined' && !prefersReducedMotion()) {
    root.classList.add('theme-transitioning')
    if (transitionTimer !== null) window.clearTimeout(transitionTimer)
    transitionTimer = window.setTimeout(() => {
      root.classList.remove('theme-transitioning')
      transitionTimer = null
    }, 200)
  }

  root.dataset.theme = actual
  root.classList.toggle('dark', actual === 'dark')

  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
  if (meta !== null) meta.content = actual === 'dark' ? '#0E1116' : '#F2F4F7'
  return actual
}

export function setMode(mode: ThemeMode): ResolvedTheme {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, mode)
  } catch {
    // 隐私模式 / 存储被禁：主题仍然生效
  }
  return applyTheme(mode, true)
}

export function initTheme(): () => void {
  let mode = readMode()
  applyTheme(mode)

  const query = window.matchMedia?.('(prefers-color-scheme: dark)')
  if (query === undefined) return () => {}

  const onChange = (): void => {
    if (mode === 'auto') applyTheme(mode)
  }
  query.addEventListener('change', onChange)

  const onStorage = (event: StorageEvent): void => {
    if (event.key !== THEME_STORAGE_KEY) return
    mode = readMode()
    applyTheme(mode)
  }
  window.addEventListener('storage', onStorage)

  return () => {
    query.removeEventListener('change', onChange)
    window.removeEventListener('storage', onStorage)
  }
}
