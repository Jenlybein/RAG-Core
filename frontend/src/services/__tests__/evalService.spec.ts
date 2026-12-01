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
  EVAL_STAGE_OPTIONS,
  compareEvalRuns,
  estimateEvalRun,
  exportFeedbackDraft,
  fetchEvalDatasets,
  fetchEvalRun,
  fetchEvalRunReport,
  fetchEvalRuns,
  importEvalDataset,
  setEvalRunBaseline,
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

    await estimateEvalRun({ dataset_id: 'golden-v1', run_type: 'suite_r', conditions: ['A', 'B'] })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs/estimate', {
      dataset_id: 'golden-v1',
      run_type: 'suite_r',
      conditions: ['A', 'B'],
    })

    await triggerEvalRun({ dataset_id: 'ds-1', select: 'stage1', confirm_budget: true })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs', {
      dataset_id: 'ds-1',
      select: 'stage1',
      confirm_budget: true,
    })

    await triggerEvalRun({ dataset_id: 'golden-v1', run_type: 'suite_r', confirm_budget: true })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs', {
      dataset_id: 'golden-v1',
      run_type: 'suite_r',
      confirm_budget: true,
    })

    await fetchEvalRuns(10)
    expect(getMock).toHaveBeenCalledWith('/console/eval/runs', { params: { limit: 10 } })

    await fetchEvalRun('run-123')
    expect(getMock).toHaveBeenCalledWith('/console/eval/runs/run-123')

    await compareEvalRuns('run-1', 'run-2')
    expect(getMock).toHaveBeenCalledWith('/console/eval/compare', {
      params: { base_run_id: 'run-1', target_run_id: 'run-2' },
    })

    await setEvalRunBaseline('run-2')
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs/run-2/baseline')

    await fetchEvalRunReport('run-2')
    expect(getMock).toHaveBeenCalledWith('/console/eval/runs/run-2/report')
  })

  it('exposes unified Stage 0~7 ladder options including Stage 7 Controlled Research and Suite R', async () => {
    postMock.mockResolvedValue({})

    const values = EVAL_STAGE_OPTIONS.map((opt) => opt.value)
    expect(values).toEqual([
      'all',
      'stage0',
      'stage1',
      'stage2',
      'stage3',
      'stage4',
      'stage5',
      'stage6',
      'stage7',
      'suite_r',
    ])
    expect(EVAL_STAGE_OPTIONS[0].label).toContain('Stage 0 ~ Stage 7')
    expect(EVAL_STAGE_OPTIONS.find((o) => o.value === 'stage7')?.label).toContain('Stage 7')

    await estimateEvalRun({ dataset_id: 'hard-distractor-v1', select: 'stage7' })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs/estimate', {
      dataset_id: 'hard-distractor-v1',
      select: 'stage7',
    })

    await triggerEvalRun({
      dataset_id: 'hard-distractor-v1',
      select: '0-7',
      confirm_budget: true,
    })
    expect(postMock).toHaveBeenCalledWith('/console/eval/runs', {
      dataset_id: 'hard-distractor-v1',
      select: '0-7',
      confirm_budget: true,
    })
  })
})
