// @vitest-environment jsdom
import * as echartsCore from 'echarts/core'
import { afterEach, describe, expect, it } from 'vitest'

import { chartPalette } from '../charts'

const COLOR_KEYS = [
  'ink',
  'muted',
  'line',
  'accent',
  'warm',
  'violet',
  'teal',
  'danger',
  'surface',
] as const

const CSS_VARS = [
  '--c-ink',
  '--c-muted',
  '--c-line',
  '--c-accent',
  '--c-danger',
  '--c-surface',
] as const

function applyTokens(tokens: Record<(typeof CSS_VARS)[number], string>): void {
  for (const [name, value] of Object.entries(tokens)) {
    document.documentElement.style.setProperty(name, value)
  }
}

afterEach(() => {
  for (const name of CSS_VARS) {
    document.documentElement.style.removeProperty(name)
  }
})

describe('chartPalette：输出 zrender 可解析的逗号分隔 RGB 色彩', () => {
  it('浅色主题令牌（空格三元组）被转换为逗号分隔 rgb()，经真实 zrender liftColor 不返回 undefined', () => {
    applyTokens({
      '--c-ink': '17 24 39',
      '--c-muted': '82 91 105',
      '--c-line': '221 226 234',
      '--c-accent': '0 102 204',
      '--c-danger': '220 38 38',
      '--c-surface': '255 255 255',
    })

    const palette = chartPalette()

    expect(palette.accent).toBe('rgb(0, 102, 204)')
    expect(palette.danger).toBe('rgb(220, 38, 38)')

    for (const key of COLOR_KEYS) {
      const color = palette[key]
      const lifted = echartsCore.color.liftColor(color)
      expect(lifted, `palette.${key} (${color}) 被 zrender liftColor 解析失败`).toBeDefined()
      expect(typeof lifted).toBe('string')
    }
  })

  it('深色主题令牌同样输出逗号分隔 rgb() 并通过真实 zrender liftColor 提亮', () => {
    applyTokens({
      '--c-ink': '240 243 247',
      '--c-muted': '139 148 158',
      '--c-line': '48 54 65',
      '--c-accent': '77 163 255',
      '--c-danger': '248 113 113',
      '--c-surface': '22 27 34',
    })

    const palette = chartPalette()

    expect(palette.accent).toBe('rgb(77, 163, 255)')
    for (const key of COLOR_KEYS) {
      const lifted = echartsCore.color.liftColor(palette[key])
      expect(lifted, `dark palette.${key} (${palette[key]}) 解析失败`).toBeDefined()
    }
  })
})
