import { beforeEach, describe, expect, it, vi } from 'vitest'

const { getMock, postMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
}))

vi.mock('../../lib/consoleHttp', () => ({
  consoleHttp: {
    get: getMock,
    post: postMock,
  },
}))

import {
  estimateEvalRun,
  exportFeedbackDraft,
  fetchEvalDatasets,
  fetchEvalRun,
  fetchEvalRuns,
  importEvalDataset,
  triggerEvalRun,
} from '../evalService'

describe('evalService', () => {
  beforeEach(() => {
    getMock.mockReset()
    postMock.mockReset()
  })

  it('calls dataset, estimate, and run endpoints with expected paths', async () => {
    getMock.mockResolvedValue({ items: [] })
    postMock.mockResolvedValue({})

    await fetchEvalDatasets()
    expect(getMock).toHaveBeenCalledWith('/console/eval/datasets')

    await importEvalDataset({
      id: 'ds-1',
      name: '测试集',
      payload: { k: 5, questions: [] },
    })
    expect(postMock).toHaveBeenCalledWith('/console/eval/datasets', {
      id: 'ds-1',
      name: '测试集',
      payload: { k: 5, questions: [] },
    })

    await exportFeedbackDraft({ max_score: 2, days: 7 })
    expect(postMock).toHaveBeenCalledWith('/console/eval/datasets/export-feedback', {
      max_score: 2,
      days: 7,
    })

    await estimateEvalRun({ dataset_id: 'ds-1', select: 'all' })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs/estimate', {
      dataset_id: 'ds-1',
      select: 'all',
    })

    await triggerEvalRun({ dataset_id: 'ds-1', select: 'stage1', confirm_budget: true })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs', {
      dataset_id: 'ds-1',
      select: 'stage1',
      confirm_budget: true,
    })

    await fetchEvalRuns(10)
    expect(getMock).toHaveBeenCalledWith('/console/eval/runs', { params: { limit: 10 } })

    await fetchEvalRun('run-123')
    expect(getMock).toHaveBeenCalledWith('/console/eval/runs/run-123')
  })
})
