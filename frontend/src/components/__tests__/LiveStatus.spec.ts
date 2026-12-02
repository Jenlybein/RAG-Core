// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import LiveStatus from '../LiveStatus.vue'

const stubs = {
  ElTooltip: {
    template: '<div class="el-tooltip-stub"><slot /><div class="tooltip-content"><slot name="content" /></div></div>',
  },
  ElButton: {
    props: ['loading'],
    emits: ['click'],
    template: '<button type="button" :data-loading="loading" @click="$emit(\'click\')"><slot /></button>',
  },
  ElIcon: {
    template: '<span class="el-icon-stub"><slot /></span>',
  },
}

describe('LiveStatus', () => {
  it('SSE 已连接时显示「实时同步」绿点胶囊与 InfoHint，彻底不含旧的 60 秒静默检查文案', () => {
    const wrapper = mount(LiveStatus, {
      props: {
        updatedAt: '2026-12-02T10:30:00.000Z',
        mode: 'idle',
        sseState: 'connected',
      },
      global: { stubs },
    })

    const text = wrapper.text()
    expect(text).toContain('实时同步')
    expect(text).not.toContain('60 秒')
    expect(text).not.toContain('不会自己跳到最新')
    expect(wrapper.find('[data-testid="live-status-pill"]').attributes('data-variant')).toBe(
      'connected',
    )
    expect(wrapper.find('.tooltip-content').text()).toContain('上次同步')
  })

  it('SSE 断开且存在在途文档时显示「同步中」降级轮询状态，重连且空闲时显示「重连中」', async () => {
    const wrapper = mount(LiveStatus, {
      props: {
        updatedAt: '2026-12-02T10:30:00.000Z',
        mode: 'live',
        sseState: 'reconnecting',
      },
      global: { stubs },
    })

    expect(wrapper.text()).toContain('同步中')
    expect(wrapper.find('[data-testid="live-status-pill"]').attributes('data-variant')).toBe(
      'polling',
    )

    await wrapper.setProps({ mode: 'idle', sseState: 'reconnecting' })
    expect(wrapper.text()).toContain('重连中')
    expect(wrapper.find('[data-testid="live-status-pill"]').attributes('data-variant')).toBe(
      'reconnecting',
    )

    await wrapper.setProps({ mode: 'idle', sseState: 'disconnected' })
    expect(wrapper.find('[data-testid="live-status-pill"]').attributes('data-variant')).toBe('idle')
    expect(wrapper.text()).toContain('更新于')
  })

  it('点击刷新图标按钮触发 refresh 事件', async () => {
    const wrapper = mount(LiveStatus, {
      props: {
        updatedAt: null,
        mode: 'idle',
        sseState: 'connected',
      },
      global: { stubs },
    })

    await wrapper.find('[data-testid="live-status-refresh"]').trigger('click')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
  })
})
