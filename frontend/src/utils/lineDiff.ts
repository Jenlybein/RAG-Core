/**
 * 轻量纯 JS 行级 Diff 工具（零外部依赖），用于版本历史抽屉内对比历史版本与当前在线版本。
 */

export type DiffLineKind = 'equal' | 'added' | 'removed'

export interface DiffLine {
  kind: DiffLineKind
  oldLine: number | null
  newLine: number | null
  text: string
}

export interface LineDiffResult {
  lines: DiffLine[]
  added: number
  removed: number
  truncated: boolean
}

const MAX_LCS_CELLS = 400_000

function splitLines(text: string): string[] {
  if (text === '') return []
  return text.replace(/\r\n/g, '\n').split('\n')
}

/**
 * 计算从 `baseText`（历史版本）到 `targetText`（当前版本）的行级差异。
 * 当文档行数乘积超出预算时降级为按行位置对比，避免超大文档阻塞主线程。
 */
export function computeLineDiff(baseText: string, targetText: string): LineDiffResult {
  const oldLines = splitLines(baseText)
  const newLines = splitLines(targetText)
  const m = oldLines.length
  const n = newLines.length

  if (m === 0 && n === 0) {
    return { lines: [], added: 0, removed: 0, truncated: false }
  }

  // 裁剪首尾完全相同的公共前后缀，大幅缩小 LCS 矩阵
  let prefix = 0
  while (prefix < m && prefix < n && oldLines[prefix] === newLines[prefix]) {
    prefix += 1
  }
  let suffix = 0
  while (
    suffix < m - prefix &&
    suffix < n - prefix &&
    oldLines[m - 1 - suffix] === newLines[n - 1 - suffix]
  ) {
    suffix += 1
  }

  const lines: DiffLine[] = []
  for (let i = 0; i < prefix; i += 1) {
    lines.push({ kind: 'equal', oldLine: i + 1, newLine: i + 1, text: oldLines[i] })
  }

  const midOld = oldLines.slice(prefix, m - suffix)
  const midNew = newLines.slice(prefix, n - suffix)
  const midM = midOld.length
  const midN = midNew.length

  let added = 0
  let removed = 0
  let truncated = false

  if (midM * midN <= MAX_LCS_CELLS) {
    const dp: Int32Array[] = Array.from({ length: midM + 1 }, () => new Int32Array(midN + 1))
    for (let i = midM - 1; i >= 0; i -= 1) {
      const row = dp[i]
      const nextRow = dp[i + 1]
      const a = midOld[i]
      for (let j = midN - 1; j >= 0; j -= 1) {
        if (a === midNew[j]) {
          row[j] = nextRow[j + 1] + 1
        } else {
          row[j] = nextRow[j] >= row[j + 1] ? nextRow[j] : row[j + 1]
        }
      }
    }

    let i = 0
    let j = 0
    while (i < midM && j < midN) {
      if (midOld[i] === midNew[j]) {
        lines.push({
          kind: 'equal',
          oldLine: prefix + i + 1,
          newLine: prefix + j + 1,
          text: midOld[i],
        })
        i += 1
        j += 1
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        lines.push({
          kind: 'removed',
          oldLine: prefix + i + 1,
          newLine: null,
          text: midOld[i],
        })
        removed += 1
        i += 1
      } else {
        lines.push({
          kind: 'added',
          oldLine: null,
          newLine: prefix + j + 1,
          text: midNew[j],
        })
        added += 1
        j += 1
      }
    }
    while (i < midM) {
      lines.push({ kind: 'removed', oldLine: prefix + i + 1, newLine: null, text: midOld[i] })
      removed += 1
      i += 1
    }
    while (j < midN) {
      lines.push({ kind: 'added', oldLine: null, newLine: prefix + j + 1, text: midNew[j] })
      added += 1
      j += 1
    }
  } else {
    truncated = true
    for (let i = 0; i < midM; i += 1) {
      lines.push({ kind: 'removed', oldLine: prefix + i + 1, newLine: null, text: midOld[i] })
      removed += 1
    }
    for (let j = 0; j < midN; j += 1) {
      lines.push({ kind: 'added', oldLine: null, newLine: prefix + j + 1, text: midNew[j] })
      added += 1
    }
  }

  for (let k = 0; k < suffix; k += 1) {
    const oldIdx = m - suffix + k
    const newIdx = n - suffix + k
    lines.push({
      kind: 'equal',
      oldLine: oldIdx + 1,
      newLine: newIdx + 1,
      text: oldLines[oldIdx],
    })
  }

  return { lines, added, removed, truncated }
}
