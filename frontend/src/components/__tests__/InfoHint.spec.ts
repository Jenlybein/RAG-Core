// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { ElTooltip } from 'element-plus'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import InfoHint from '../InfoHint.vue'
import INFO_HINT_RAW from '../InfoHint.vue?raw'

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('InfoHint：全局圆圈 ⓘ 悬停/聚焦说明微组件', () => {
  it('渲染可访问的 button[type=button] 触发器并携带自定义 aria-label', () => {
    const wrapper = mount(InfoHint, {
      props: {
        text: '仅统计结局已知的请求。',
        label: '成功率口径说明',
      },
      global: {
        components: { ElTooltip },
      },
      attachTo: document.body,
    })

    const button = wrapper.find('button')
    expect(button.exists()).toBe(true)
    expect(button.attributes('type')).toBe('button')
    expect(button.attributes('aria-label')).toBe('成功率口径说明')
    expect(button.find('svg').exists()).toBe(true)

    wrapper.unmount()
  })

  it('将 ElTooltip 挂载到 body（teleported）并支持 hover 与键盘 focus 触发', async () => {
    vi.useFakeTimers()

    const wrapper = mount(InfoHint, {
      props: {
        text: '左轴为调用次数，右轴为切块 token。',
      },
      global: {
        components: { ElTooltip },
      },
      attachTo: document.body,
    })

    const tooltip = wrapper.findComponent(ElTooltip)
    expect(tooltip.exists()).toBe(true)
    expect(tooltip.props('teleported')).toBe(true)
    expect(tooltip.props('trigger')).toEqual(['hover', 'focus'])

    const button = wrapper.find('button')
    await button.trigger('focus')
    vi.advanceTimersByTime(120)
    await nextTick()

    expect(document.body.textContent).toContain('左轴为调用次数，右轴为切块 token。')

    await button.trigger('blur')
    vi.advanceTimersByTime(120)
    await nextTick()

    await button.trigger('mouseenter')
    vi.advanceTimersByTime(120)
    await nextTick()

    expect(document.body.textContent).toContain('左轴为调用次数，右轴为切块 token。')

    wrapper.unmount()
  })

  it('支持默认插槽自定义内容并尊重 prefers-reduced-motion', async () => {
    vi.useFakeTimers()

    const wrapper = mount(InfoHint, {
      slots: {
        default: '<span>自定义口径说明</span>',
      },
      global: {
        components: { ElTooltip },
      },
      attachTo: document.body,
    })

    await wrapper.find('button').trigger('focus')
    vi.advanceTimersByTime(120)
    await nextTick()

    expect(document.body.textContent).toContain('自定义口径说明')
    expect(INFO_HINT_RAW).toContain('prefers-reduced-motion')

    wrapper.unmount()
  })
})
