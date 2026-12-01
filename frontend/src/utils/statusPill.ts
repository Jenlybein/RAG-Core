import type { CSSProperties } from 'vue'

/**
 * 账号 / Key 「生效中 / 已停用」状态徽章的唯一样式来源。
 * 全部走 `tokens.css` 的语义 CSS 变量，浅色与深色自动匹配并满足 WCAG 4.5:1。
 */

const ACTIVE: CSSProperties = {
  backgroundColor: 'rgb(var(--c-ok-bg))',
  color: 'rgb(var(--c-ok))',
}
const INACTIVE: CSSProperties = {
  backgroundColor: 'rgb(var(--c-unknown-bg))',
  color: 'rgb(var(--c-unknown))',
}

const LABELS: Record<string, string> = { active: '正常', disabled: '已停用' }

export function statusPillStyle(status: string | null | undefined): CSSProperties {
  return status === 'active' ? ACTIVE : INACTIVE
}

export function statusLabel(status: string | null | undefined): string {
  if (status === null || status === undefined) return ''
  return LABELS[status] ?? status
}

export function keyStatusLabel(status: string | null | undefined): string {
  if (status === 'active') return '生效中'
  return statusLabel(status)
}
