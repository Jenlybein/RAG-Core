/**
 * 检索调试台结构守卫（#282 视觉重构同步更新）：
 *
 * 1. **API Key 顶栏胶囊化**：状态胶囊 + `el-popover` 粘贴/应用/清除，保留 `sessionStorage` 预填与自动应用，
 *    失败原样展示后端错误信息并置灰选库；
 * 2. **不调 `GET /console/keys`**：身份与可见范围仅由数据面 `GET /api/v1/knowledge-bases` 验证；
 * 3. **选库弹窗只剩知识库**；
 * 4. **去噪与四能力专属视图**：统一标题「检索调试台」零副标题、开发模式紧凑胶囊 `开发模式` + `InfoHint`、
 *    四模式分段控件、`rewrite` 对比条、`research` 综合回答与引用联动、`decompose` 空态不隐藏双视图、
 *    右栏可折叠与 `trace_id` 联动。
 */

import { describe, expect, it } from 'vitest'

import DATA_PLANE_PANEL from '../../components/DataPlanePanel.vue?raw'
import SESSION from '../../lib/apiKeySession.ts?raw'
import PAGE from '../RetrievePage.vue?raw'

function count(source: string, needle: string): number {
  return source.split(needle).length - 1
}

describe('顶栏去噪与 API Key 状态胶囊（#282）', () => {
  it('页头统一为「检索调试台」且无冗余副标题，开发模式以紧凑胶囊 + InfoHint 呈现', () => {
    expect(PAGE).toContain('title="检索调试台"')
    expect(PAGE).not.toContain('title="调试台"')
    expect(PAGE).not.toContain('subtitle=')
    expect(PAGE).toContain('开发模式')
    expect(PAGE).toContain('<InfoHint')
  })

  it('API Key 收纳进顶栏胶囊 + el-popover，支持粘贴、回车应用、清除与直达 /keys', () => {
    expect(PAGE).toContain('<el-popover')
    expect(PAGE).toContain('placeholder="粘贴 API Key（rc_live_…）"')
    expect(PAGE).toContain('type="password"')
    expect(PAGE).toContain('show-password')
    expect(PAGE).toContain('@click="applyKey()"')
    expect(PAGE).toContain('@keyup.enter="applyKey()"')
    expect(PAGE).toContain('clearAppliedKey')
    expect(PAGE).toContain('去 API Key 页获取')
    expect(PAGE).toContain("router.push('/keys')")
  })

  it('验证失败展示后端原话，并把选库入口置灰', () => {
    expect(PAGE).toContain('keyVerified')
    expect(PAGE).toContain('backendErrorText')
    expect(PAGE).toContain('keyApplyError')
    expect(PAGE).toContain('text-fail')
    expect(PAGE).toContain(':disabled="pickerDisabled"')
    expect(PAGE).toContain('if (pickerDisabled.value) return')
  })

  it('应用时先清空已选库并提示「Key 已更换，请重新选库」', () => {
    const apply = PAGE.slice(PAGE.indexOf('function applyKey'), PAGE.indexOf('function applyKey') + 1600)
    expect(apply).toContain('store.selectedCount > 0')
    expect(apply).toContain('allowedKbIds: []')
    expect(apply).toContain("ElMessage.info('Key 已更换，请重新选库')")
    expect(apply.indexOf('store.selectKey')).toBeLessThan(apply.indexOf('applySerial.value += 1'))
  })

  it('sessionStorage 键存在，且挂载时预填 + 自动应用一次，清除时同步清 storage', () => {
    expect(PAGE).toContain('readRetrieveApiKey()')
    expect(PAGE).toContain('writeRetrieveApiKey(raw)')
    expect(PAGE).toContain('clearRetrieveApiKey()')
    expect(PAGE).toContain('if (initialStoredKey !== null) applyKey({ silent: true })')
    expect(SESSION).toContain("RETRIEVE_API_KEY_STORAGE_KEY = 'rag-console:api-key'")
    expect(SESSION).toContain('sessionStorage')
  })
})

describe('不再拉 Key 列表', () => {
  it('调试台不 import keyService / 不用 KEYS_QUERY_KEY / 不调 fetchKeys', () => {
    expect(PAGE).not.toContain('fetchKeys')
    expect(PAGE).not.toContain('KEYS_QUERY_KEY')
    expect(PAGE).not.toContain("from '../services/keyService'")
  })

  it('旧的「粘贴 API Key」弹窗与「换一把 Key」按钮已删除', () => {
    expect(PAGE).not.toContain('title="粘贴 API Key"')
    expect(PAGE).not.toContain('换一把 Key')
    expect(PAGE).not.toContain('openPasteDialog')
    expect(PAGE).not.toContain('submitPastedKey')
    expect(PAGE).not.toContain('用它发起检索')
  })
})

describe('选择知识库弹窗与范围校验', () => {
  it('命令条有「选择知识库」入口 + 已选摘要纯函数', () => {
    const entry = PAGE.indexOf('@click="openKbDialog"')
    expect(entry).toBeGreaterThan(0)
    expect(PAGE.slice(entry - 400, entry + 1200)).toContain('选择知识库')
    expect(PAGE).toContain('selectedKbSummary(store.selectedCount)')
    expect(PAGE).not.toContain('已选 {{ store.selectedCount }} 个库')
  })

  it('弹窗标题与内容只剩知识库；底部是取消 / 确定', () => {
    expect(PAGE).toContain('title="选择知识库"')
    expect(PAGE).toContain(':model-value="dialogSelection"')
    expect(PAGE).toContain('@update:model-value="onSelectionChange"')
    expect(PAGE).toContain('>取消</el-button>')
    expect(PAGE).toContain('>确定</el-button>')
    expect(PAGE).toContain('store.setSelection(dialogSelection.value)')
    const dialog = PAGE.slice(PAGE.indexOf('title="选择知识库"'), PAGE.indexOf('</el-dialog>'))
    expect(dialog).not.toContain('当前 Key')
    expect(dialog).not.toContain('粘贴 API Key')
    expect(dialog).not.toContain('换一把 Key')
    expect(dialog).not.toContain('密钥配置（只读）')
  })

  it('旧入口「选 Key 与库」「修改配置」不再出现', () => {
    expect(PAGE).not.toContain('选 Key 与库')
    expect(PAGE).not.toContain('修改配置')
    expect(PAGE).not.toContain('title="修改检索配置"')
  })
})

describe('能力选择不再按授权位置灰', () => {
  it('四种能力采用分段控件且始终可选，悬停提示保留', () => {
    expect(PAGE).not.toContain('capabilityAllowed')
    expect(PAGE).not.toContain(':disabled="policy !== null')
    expect(count(PAGE, 'option.hint')).toBeGreaterThan(0)
  })
})

describe('四能力专属视图与双栏检视器接入（#246 / #282）', () => {
  it('挂载 DecomposeResultView 渲染双视图，且空结果时不隐藏分解双视图', () => {
    expect(PAGE).toContain("import DecomposeResultView from '../components/DecomposeResultView.vue'")
    expect(PAGE).toContain('decomposeResult')
    expect(PAGE).toContain('<DecomposeResultView')
    expect(PAGE).toContain('v-if="decomposeResult !== null"')
    expect(PAGE).not.toContain('v-if="decomposeResult !== null && emptyCopy === null"')
  })

  it('接入 ResearchResultCard、rewrite 对比条、右栏折叠与 Research 进入对比历史', () => {
    expect(PAGE).toContain("import ResearchResultCard from '../components/ResearchResultCard.vue'")
    expect(PAGE).toContain('rewriteSummary')
    expect(PAGE).toContain('researchToCompareData')
    expect(PAGE).toContain('inspectorOpen')
  })
})

describe('回归守卫：Research 评分可用与 DataPlanePanel 渲染 code 标签', () => {
  it('评分与结果计数使用 activeRunResult（覆盖 Research 模式），且 DataPlanePanel 渲染 code 标签', () => {
    expect(PAGE).toContain('activeRunResult')
    expect(PAGE).toContain('if (activeRunResult.value === null)')
    expect(DATA_PLANE_PANEL).not.toContain('`Authorization: Bearer`')
    expect(DATA_PLANE_PANEL).toContain('<code class="mono-tag">Authorization: Bearer</code>')
  })
})
