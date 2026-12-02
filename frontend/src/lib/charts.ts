/**
 * ECharts 的按需注册（第 14 步 #203）。
 *
 * 配色从 CSS 变量里读（`tokens.css`），不在这里写死：主题（跟随系统 / 浅 / 深）由
 * `lib/theme.ts` 写进 `<html data-theme>`，图表的坐标轴、网格线、文字都会同步切换。
 */

import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

export { echarts }

export interface ChartPalette {
  ink: string
  muted: string
  line: string
  accent: string
  warm: string
  violet: string
  teal: string
  danger: string
  surface: string
  font: string
}

export const SERIES_ACCENT = 'rgb(var(--c-accent))'
export const SERIES_WARM = '#ff9f0a'
export const SERIES_VIOLET = '#5e5ce6'
export const SERIES_TEAL = '#30b0c7'

const FALLBACK: ChartPalette = {
  ink: '#111827',
  muted: '#525b69',
  line: '#dde2ea',
  accent: '#0066cc',
  warm: SERIES_WARM,
  violet: SERIES_VIOLET,
  teal: SERIES_TEAL,
  danger: '#dc2626',
  surface: '#ffffff',
  font: '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "PingFang SC", "Microsoft YaHei", sans-serif',
}

/**
 * 令牌是空格分隔 RGB 三元组（CSS Color 4），读出来必须裹成逗号分隔 `rgb(r, g, b)`：
 * ECharts 6 的 zrender `liftColor()` 会先去掉空白再按 `,` 切分，空格语法在悬停高亮时会返回 `undefined` 导致柱子消失。
 */
function readVar(styles: CSSStyleDeclaration, name: string, fallback: string): string {
  const value = styles.getPropertyValue(name).trim()
  if (value === '') return fallback
  return /^[\d.\s]+$/.test(value) ? `rgb(${value.split(/\s+/).join(', ')})` : value
}

/** 读字体栈：`--font-sans` 优先，其次回落到 `body` 实际字体，最后回落到静态栈。 */
function readFont(styles: CSSStyleDeclaration): string {
  const tokenFont = styles.getPropertyValue('--font-sans').trim()
  if (tokenFont !== '') return tokenFont
  if (typeof document !== 'undefined' && document.body) {
    const bodyFont = window.getComputedStyle(document.body).fontFamily.trim()
    if (bodyFont !== '') return bodyFont
  }
  return FALLBACK.font
}

export function chartPalette(): ChartPalette {
  if (typeof window === 'undefined') return FALLBACK
  const styles = window.getComputedStyle(document.documentElement)
  return {
    ink: readVar(styles, '--c-ink', FALLBACK.ink),
    muted: readVar(styles, '--c-muted', FALLBACK.muted),
    line: readVar(styles, '--c-line', FALLBACK.line),
    accent: readVar(styles, '--c-accent', FALLBACK.accent),
    warm: SERIES_WARM,
    violet: SERIES_VIOLET,
    teal: SERIES_TEAL,
    danger: readVar(styles, '--c-danger', FALLBACK.danger),
    surface: readVar(styles, '--c-surface', FALLBACK.surface),
    font: readFont(styles),
  }
}

export function onThemeChange(callback: () => void): () => void {
  if (typeof window === 'undefined') return () => {}
  const observer = new MutationObserver(() => callback())
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  return () => observer.disconnect()
}
