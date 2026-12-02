import { describe, expect, it } from 'vitest'

import { computeLineDiff } from '../lineDiff'

describe('computeLineDiff', () => {
  it('相同文本产生全 equal 且增删计数均为 0', () => {
    const res = computeLineDiff('a\nb\nc', 'a\nb\nc')
    expect(res.added).toBe(0)
    expect(res.removed).toBe(0)
    expect(res.lines.every((l) => l.kind === 'equal')).toBe(true)
  })

  it('准确识别新增、删除与保留行', () => {
    const res = computeLineDiff('# 标题\n旧规则\n尾行', '# 标题\n新规则 A\n新规则 B\n尾行')
    expect(res.added).toBe(2)
    expect(res.removed).toBe(1)
    expect(res.lines.map((l) => [l.kind, l.text])).toEqual([
      ['equal', '# 标题'],
      ['removed', '旧规则'],
      ['added', '新规则 A'],
      ['added', '新规则 B'],
      ['equal', '尾行'],
    ])
  })

  it('规范化 CRLF 换行不产生伪差异', () => {
    const res = computeLineDiff('a\r\nb', 'a\nb')
    expect(res.added).toBe(0)
    expect(res.removed).toBe(0)
  })
})
