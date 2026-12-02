// @vitest-environment jsdom
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import RunSummary from '../RunSummary.vue'
import type { RetrievalMetadata } from '../../types/retrieval'

vi.mock('element-plus', () => ({
  ElMessage: {
    success: vi.fn(),
    error: vi.fn(),
  },
}))

function metadataOf(): RetrievalMetadata {
  return {
    mode: 'hybrid',
    top_k: 5,
    vector_store: 'pgvector',
    trace_id: 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6',
    retrieval: {
      mode: 'hybrid',
      degraded: true,
      degraded_reason: 'rerank failed',
      empty_reason: 'no_chunks_matched',
      rerank: null,
    },
    tenant_policy: {
      plan: 'pro',
      mode: 'hybrid',
      top_k: 5,
      rerank: false,
      kb_count: 1,
      clipped: [],
    },
  }
}

const globalConfig = {
  stubs: {
    ElTooltip: { template: '<span><slot /></span>' },
    InfoHint: {
      props: ['text', 'label'],
      template: '<span class="stub-info-hint" :data-text="text" :data-label="label"><slot /></span>',
    },
    RouterLink: {
      props: ['to'],
      template:
        '<a class="stub-router-link" :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
    },
  },
}

describe('RunSummary：trace_id 联动、英文码照原文与 InfoHint 去噪', () => {
  it('顶部展示 trace_id，支持一键复制并直达 /traces?trace_id=...', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })

    const wrapper = mount(RunSummary, {
      props: { metadata: metadataOf() },
      global: globalConfig,
    })

    expect(wrapper.text()).toContain('a1b2c3d4')

    const link = wrapper.get('[data-testid="trace-link"]')
    expect(link.attributes('data-to')).toContain('/traces')
    expect(link.attributes('data-to')).toContain('a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6')

    await wrapper.get('[data-testid="copy-trace-id"]').trigger('click')
    expect(writeText).toHaveBeenCalledWith('a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6')
  })

  it('渲染出四个英文码原文与「—」占位', () => {
    const wrapper = mount(RunSummary, {
      props: { metadata: metadataOf() },
      global: globalConfig,
    })

    const text = wrapper.text()
    expect(text).toContain('hybrid')
    expect(text).toContain('pgvector')
    expect(text).toContain('rerank failed')
    expect(text).toContain('no_chunks_matched')
    expect(text).toContain('—')
  })

  it('降级时横幅写明 degraded 与原因原文', () => {
    const wrapper = mount(RunSummary, {
      props: { metadata: metadataOf() },
      global: globalConfig,
    })

    expect(wrapper.text()).toContain('degraded = true')
    expect(wrapper.text()).toContain('rerank failed')
  })

  it('tenant_policy 说明收进 InfoHint，响应缺失时不渲染空策略行也不堆叠大段脚注', () => {
    const withoutPolicy = metadataOf()
    delete withoutPolicy.tenant_policy

    const wrapper = mount(RunSummary, {
      props: { metadata: withoutPolicy },
      global: globalConfig,
    })

    expect(wrapper.text()).not.toContain('只有经套餐门禁解析的调用才有这一栏')
    expect(wrapper.text()).not.toContain('tenant_policy.plan')

    const hint = wrapper.find('.stub-info-hint')
    expect(hint.exists()).toBe(true)
    expect(hint.attributes('data-text')).toContain('tenant_policy')
  })
})
