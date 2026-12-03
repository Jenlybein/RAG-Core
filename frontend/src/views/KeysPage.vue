<script setup lang="ts">
/**
 * `/keys`：本租户的密钥策略分组视图 + 全部密钥速查 + 签发（新建独立策略 / 复用已有策略）
 * + 重新生成 + 提前作废过渡 Key + 编辑共享策略（含影响警示）+ 删除空闲策略。
 *
 * 页面自己只做三件事：什么时候请求（`useQuery` / 直接 await 的写操作）、弹哪个框、
 * 把结果放到哪。请求形状归 `services/keyService.ts`，判定（哪些字段算改动、预设怎么填、
 * 过渡期还剩多久）归 `utils/keyPolicy.ts` / `utils/keyRotation.ts`——组件里不再写第二份。
 *
 * 三条与安全相关的取舍（issue #92，ADR-0004 修订版）：
 *
 * - **列表里只有打码形态**。库里只存 scrypt 哈希与末 5 位，原文只在**签发 / 重新生成
 *   那一刻**的响应里出现过一次（`key_plaintext`），所以页面没有「显示原文」这个动作可做；
 *   能做的是在弹窗里当场把那一串交给人（复制 / 直接去调试台试一把），关掉就不再保留；
 * - **重新生成 ≠ 签发**：前者给同一把 Key 换凭证，旧明文进入 24 小时过渡期；后者是新增
 *   一把，不影响任何旧 Key。两条路径的警示文案因此不能共用——签发路径里提「过渡 Key」
 *   会让用户以为签发会动到别的 Key；
 * - 管理员的 `tenant_id` 为空，用户面板接口对他一律 20011；路由守卫（#85）已经把他挡在
 *   `/admin/*`，本页不重写这道判定。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ConfirmDialog from '../components/ConfirmDialog.vue'
import KeyPolicyEditor from '../components/KeyPolicyEditor.vue'
import OneTimeKeyDialog from '../components/OneTimeKeyDialog.vue'
import PageHeader from '../components/PageHeader.vue'
import { writeRetrieveApiKey } from '../lib/apiKeySession'
import { ApiError } from '../lib/envelope'
import { CONSOLE_ME_QUERY_KEY, fetchMe } from '../services/console'
import {
  KEYS_QUERY_KEY,
  KEY_POLICIES_QUERY_KEY,
  createKey,
  deleteKey,
  deleteKeyPolicy,
  fetchKeyPolicies,
  fetchKeys,
  patchPolicy,
  regenerateKey,
  revokePreviousKey,
} from '../services/keyService'
import { KNOWLEDGE_BASE_TREE_QUERY_KEY, fetchTree } from '../services/knowledgeBaseService'
import { useRetrieveStore } from '../stores/retrieve'
import {
  DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
  DECOMPOSE_PER_SUB_TOP_K_DEFAULT,
  MAX_UNIT_CHARS_DEFAULT,
  RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
  RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
  RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
  RESEARCH_MAX_MODEL_CALLS_DEFAULT,
  RESEARCH_MAX_POINTS_DEFAULT,
  RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
  TOP_K_DEFAULT,
  type IssuedKeyData,
  type KbOption,
  type KeyData,
  type KeyPolicyData,
  type KeyPolicyGroupData,
  type KeySummaryItem,
  type PolicyForm,
} from '../types/key'
import {
  buildPolicyPatch,
  decomposeParamsValid,
  policyFormFrom,
  researchParamsValid,
  toPolicyInput,
} from '../utils/keyPolicy'
import { isTransitionActive, prevKeyTooltip } from '../utils/keyRotation'
import { keyStatusLabel, statusPillStyle } from '../utils/statusPill'

const route = useRoute()
const router = useRouter()
const queryClient = useQueryClient()
const retrieveStore = useRetrieveStore()

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    const base = error.code === -1 ? error.message : `${error.message}（业务码 ${error.code}）`
    // 20015 的通用文案（「参数非法或配置互相矛盾」）说不出到底是哪一项；配置自洽校验的
    // 细节只在后端原文里，排版上附在后面，用户才知道该改哪个开关。
    if (error.code === 20015 && error.backendMsg !== '') return `${base}：${error.backendMsg}`
    return base
  }
  return error instanceof Error ? error.message : String(error)
}

async function invalidateAllKeyQueries(): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: KEYS_QUERY_KEY })
  await queryClient.invalidateQueries({ queryKey: KEY_POLICIES_QUERY_KEY })
}

// —— 视图切换：按策略分组（默认） / 全部密钥（扁平速查） ——

type ViewMode = 'grouped' | 'flat'
const viewMode = ref<ViewMode>('grouped')
const flatSearch = ref('')

// —— 读：我的套餐 / 控制面树 / 策略分组 / Key 列表 ——

const meQuery = useQuery({
  queryKey: CONSOLE_ME_QUERY_KEY,
  queryFn: fetchMe,
  retry: false,
})
const plan = computed(() => meQuery.data.value?.plan ?? null)

const treeQuery = useQuery({
  // 与列表页 / 检索页共用同一份树缓存：库清单本来就是同一个接口。
  queryKey: KNOWLEDGE_BASE_TREE_QUERY_KEY,
  queryFn: fetchTree,
  retry: false,
})
const kbOptions = computed<KbOption[]>(() =>
  (treeQuery.data.value ?? []).map((node) => ({ kb_id: node.kb_id, name: node.name })),
)

const policiesQuery = useQuery({
  queryKey: KEY_POLICIES_QUERY_KEY,
  queryFn: fetchKeyPolicies,
  retry: false,
})
const policyGroups = computed<KeyPolicyGroupData[]>(() => policiesQuery.data.value ?? [])
const policiesError = computed(() =>
  policiesQuery.error.value === null ? '' : errorText(policiesQuery.error.value),
)
const policiesPending = policiesQuery.isPending

const keysQuery = useQuery({
  queryKey: KEYS_QUERY_KEY,
  queryFn: fetchKeys,
  retry: false,
})
const keys = computed<KeyData[]>(() => keysQuery.data.value ?? [])
const keysError = computed(() =>
  keysQuery.error.value === null ? '' : errorText(keysQuery.error.value),
)
// 模板只对顶层 ref 自动解包；`keysQuery.isPending` 是嵌套的 Ref，先摘出来再用。
const keysPending = keysQuery.isPending

const filteredKeys = computed<KeyData[]>(() => {
  const kw = flatSearch.value.trim().toLowerCase()
  if (kw === '') return keys.value
  return keys.value.filter((item) => {
    const label = (item.label ?? '').toLowerCase()
    const masked = item.key_masked.toLowerCase()
    const policyName = (item.policy?.name ?? '').toLowerCase()
    return label.includes(kw) || masked.includes(kw) || policyName.includes(kw)
  })
})

// —— 行数据与策略摘要辅助 ——

type KeyActionTarget = Pick<
  KeyData,
  'key_id' | 'label' | 'key_masked' | 'status' | 'prev_key_masked' | 'prev_key_expires_at' | 'rotated_at'
>

function isKeyRow(row: unknown): row is KeyData {
  return (
    typeof row === 'object' &&
    row !== null &&
    'key_id' in row &&
    'key_masked' in row &&
    'status' in row &&
    'policy' in row
  )
}

function isKeyActionTarget(row: unknown): row is KeyActionTarget {
  return (
    typeof row === 'object' &&
    row !== null &&
    'key_id' in row &&
    'key_masked' in row &&
    'status' in row
  )
}

interface KeySpecGroups {
  strategy: string
  capabilities: string
  scopeQuota: string
}

function policyCapabilityBadges(policy: KeyPolicyData): string[] {
  const badges: string[] = []
  if (policy.retrieve_allowed) badges.push('检索')
  if (policy.rewrite_allowed) badges.push('改写')
  if (policy.decompose_allowed) badges.push('分解')
  if (policy.research_allowed) badges.push('研究')
  if (policy.rerank_allowed) badges.push('重排')
  return badges
}

function policyBriefSummary(policy: KeyPolicyData): string {
  return `${policy.retrieval_mode} · top_k ${policy.retrieval_top_k}${policy.retrieval_rerank ? ' · 重排' : ''} · ${policy.retrieve_qps} QPS / ${policy.retrieve_daily} 日限`
}

function keySpecGroups(row: KeyData): KeySpecGroups {
  const policy: KeyPolicyData | null = row.policy
  if (policy === null) {
    return { strategy: '配置缺失', capabilities: '无', scopeQuota: '—' }
  }
  const capabilities: string[] = []
  if (policy.retrieve_allowed) capabilities.push('retrieve')
  if (policy.rewrite_allowed) capabilities.push('rewrite')
  if (policy.decompose_allowed) capabilities.push('decompose')
  if (policy.research_allowed) capabilities.push('research')
  if (policy.rerank_allowed) capabilities.push('rerank')
  return {
    strategy: `${policy.retrieval_mode} · top_k ${policy.retrieval_top_k}${policy.retrieval_rerank ? ' · 重排' : ''}`,
    capabilities: capabilities.length === 0 ? '无授权能力' : capabilities.join(' / '),
    scopeQuota: `白名单 ${policy.allowed_kb_ids.length} 个库 · ${policy.retrieve_qps} 次/秒 · ${policy.retrieve_daily} 次/天`,
  }
}

function keyLabel(row: unknown): string {
  const key = row as Pick<KeyActionTarget, 'label'>
  return key.label === null || key.label.trim() === '' ? '（未命名）' : key.label
}

function formatCreatedAt(iso: string | null): string {
  if (iso === null || iso === '') return '—'
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
}

/**
 * 这一行此刻还有过渡窗口吗。
 *
 * 判据是 `prev_key_expires_at > now`，**不是** `prev_key_masked !== null`：提前作废实现成
 * 「把截止时刻改到过去」，旧址的打码形态会保留（还要继续显示末 5 位、继续给审计用）。
 * 只看打码形态会让图标与「作废旧 Key」在窗口结束后继续挂着，点下去只剩一句
 * 「已经没有可作废的过渡 Key」。
 */
function transitionActive(row: Pick<KeyActionTarget, 'prev_key_expires_at'>): boolean {
  return isTransitionActive(row.prev_key_expires_at, Date.now())
}

/**
 * 状态徽标旁 `ⓘ` 的 tooltip。
 *
 * 只在窗口内调用（模板里有同一个 `transitionActive` 守着，图标与文案因此不会各自出现）。
 */
function prevKeyTooltipOf(row: Pick<KeyActionTarget, 'prev_key_masked' | 'prev_key_expires_at'>): string {
  if (row.prev_key_masked === null) return ''
  return prevKeyTooltip(row.prev_key_masked, row.prev_key_expires_at, Date.now())
}

// —— 策略卡片内：轻量「+ 签发新 Key」单字段弹窗 ——

const quickIssueOpen = ref(false)
const quickIssueGroup = ref<KeyPolicyGroupData | null>(null)
const quickIssueLabel = ref('')
const quickIssuing = ref(false)

function openQuickIssue(group: KeyPolicyGroupData): void {
  quickIssueGroup.value = group
  quickIssueLabel.value = ''
  quickIssueOpen.value = true
}

function closeQuickIssue(): void {
  if (quickIssuing.value) return
  quickIssueOpen.value = false
  quickIssueGroup.value = null
  quickIssueLabel.value = ''
}

async function submitQuickIssue(): Promise<void> {
  const group = quickIssueGroup.value
  if (group === null || quickIssuing.value) return
  quickIssuing.value = true
  try {
    const created = await createKey({
      label: quickIssueLabel.value,
      policy_id: group.policy.policy_id,
    })
    await invalidateAllKeyQueries()
    quickIssueOpen.value = false
    quickIssueGroup.value = null
    quickIssueLabel.value = ''
    keyDialogMode.value = 'issue'
    keyDialogTarget.value = null
    keyDialogResult.value = created
    keyDialogOpen.value = true
  } catch (error) {
    ElMessage.error({
      message: errorText(error),
      duration: 8000,
      showClose: true,
    })
  } finally {
    quickIssuing.value = false
  }
}

// —— 删除空闲策略（仅 key_count === 0 可用） ——

const pendingDeletePolicy = ref<KeyPolicyGroupData | null>(null)
const deletePolicyOpen = ref(false)
const deletingPolicy = ref(false)

const deletePolicyMessage = computed(() => {
  const group = pendingDeletePolicy.value
  if (group === null) return ''
  return `确认删除空闲策略《${group.policy.name}》？删除后无法恢复。`
})

function askDeletePolicy(group: KeyPolicyGroupData): void {
  if (group.key_count > 0) return
  pendingDeletePolicy.value = group
  deletePolicyOpen.value = true
}

async function confirmDeletePolicy(): Promise<void> {
  const group = pendingDeletePolicy.value
  if (group === null || deletingPolicy.value) return
  deletingPolicy.value = true
  try {
    await deleteKeyPolicy(group.policy.policy_id)
    await invalidateAllKeyQueries()
    ElMessage.success('空闲策略已删除')
    deletePolicyOpen.value = false
    pendingDeletePolicy.value = null
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    deletingPolicy.value = false
  }
}

// —— 签发 / 编辑策略抽屉 ——

type IssueMode = 'new' | 'reuse'

/** `null` 表示「签发一把新的」，否则是在编辑这一套策略。 */
const editingPolicy = ref<KeyPolicyData | null>(null)
/** 从扁平列表打开编辑时的来源 Key（用于标题上下文）；从策略卡片打开时为 `null`。 */
const editingKey = ref<KeyData | null>(null)
const editorOpen = ref(false)
const issueMode = ref<IssueMode>('new')
const selectedReusePolicyId = ref('')
const issueLabel = ref('')
const saving = ref(false)
const form = ref<PolicyForm>(newPolicyForm())

const selectedReuseGroup = computed<KeyPolicyGroupData | null>(
  () => policyGroups.value.find((g) => g.policy.policy_id === selectedReusePolicyId.value) ?? null,
)

/** 当前正在编辑的策略所绑定的全部 Key（用于共享策略警示条）。 */
const sharedPolicyKeys = computed<KeySummaryItem[]>(() => {
  const policy = editingPolicy.value
  if (policy === null) return []
  const group = policyGroups.value.find((g) => g.policy.policy_id === policy.policy_id)
  if (group !== undefined) return group.keys
  return keys.value
    .filter((k) => k.policy?.policy_id === policy.policy_id)
    .map((k) => ({
      key_id: k.key_id,
      label: k.label,
      key_masked: k.key_masked,
      status: k.status,
      created_at: null,
      prev_key_masked: k.prev_key_masked,
      prev_key_expires_at: k.prev_key_expires_at,
      rotated_at: k.rotated_at,
    }))
})

const isSharedPolicy = computed(() => sharedPolicyKeys.value.length >= 2)

const sharedKeySummaryText = computed(() =>
  sharedPolicyKeys.value.map((k) => `${keyLabel(k)} ${k.key_masked}`).join('、'),
)

/**
 * 新建一套配置的初始值。
 *
 * 与后端 `KeyPolicyInput` 的默认值同义：只开基线 retrieve 一个位、加工能力的两本账
 * 全 0（新 Key 不该自带一次改写或一次 Research）、形状全开、白名单空（什么都没圈定）。
 * 检索限额默认落在套餐上限内——「忘了填」不该被一个看起来合理的硬编码掩盖。
 */
function newPolicyForm(): PolicyForm {
  const planValue = plan.value
  return {
    allowed_kb_ids: [],
    retrieve_allowed: true,
    rewrite_allowed: false,
    decompose_allowed: false,
    research_allowed: false,
    rerank_allowed: false,
    retrieve_qps: planValue?.retrieve_qps ?? 1,
    retrieve_daily: planValue?.retrieve_daily ?? 1,
    rerank_qps: 0,
    rerank_daily: 0,
    llm_qps: 0,
    llm_daily: 0,
    retrieval_mode: 'vector',
    retrieval_top_k: TOP_K_DEFAULT,
    retrieval_rerank: false,
    decompose_max_sub_queries: DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
    decompose_per_sub_top_k: DECOMPOSE_PER_SUB_TOP_K_DEFAULT,
    research_max_points: RESEARCH_MAX_POINTS_DEFAULT,
    research_max_first_round_queries: RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
    research_max_followup_rounds: RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
    research_max_followup_queries: RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
    research_max_model_calls: RESEARCH_MAX_MODEL_CALLS_DEFAULT,
    research_stage_budget_seconds: RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
    include_parent: true,
    expand_table_rows: true,
    max_unit_chars: MAX_UNIT_CHARS_DEFAULT,
  }
}

function openIssue(): void {
  editingKey.value = null
  editingPolicy.value = null
  issueMode.value = 'new'
  selectedReusePolicyId.value = policyGroups.value[0]?.policy.policy_id ?? ''
  issueLabel.value = ''
  form.value = newPolicyForm()
  editorOpen.value = true
}

function openEdit(row: unknown): void {
  if (!isKeyRow(row)) return
  const key = row
  if (key.policy === null) {
    // 配置独立于 Key，可能已被删掉或指向别的租户（坏数据）。这时不编一套默认配置出来。
    ElMessage.warning('这把 Key 没有可编辑的密钥配置（配置可能已被删除），请重新签发一把')
    return
  }
  openEditPolicy(key.policy, key)
}

function openEditPolicy(policy: KeyPolicyData, sourceKey: KeyData | null = null): void {
  editingKey.value = sourceKey
  editingPolicy.value = policy
  issueLabel.value = sourceKey?.label ?? ''
  form.value = policyFormFrom(policy)
  editorOpen.value = true
}

const editorTitle = computed(() =>
  editingPolicy.value === null ? '签发 API Key' : `编辑密钥策略 · ${editingPolicy.value.name}`,
)

function closeEditor(): void {
  editorOpen.value = false
  editingKey.value = null
  editingPolicy.value = null
}

const canSave = computed(() => {
  if (saving.value) return false
  if (editingPolicy.value === null && issueMode.value === 'reuse') {
    return selectedReusePolicyId.value !== ''
  }
  if (form.value.retrieve_qps < 1 || form.value.retrieve_daily < 1) return false
  if (form.value.retrieval_top_k < 1) return false
  if (form.value.decompose_allowed && !decomposeParamsValid(form.value)) return false
  if (form.value.research_allowed && !researchParamsValid(form.value)) return false
  return true
})

async function save(): Promise<void> {
  if (!canSave.value) return
  const targetPolicy = editingPolicy.value
  if (targetPolicy === null) {
    // 签发是不可撤销的一步，而且明文只显示一次：先把这句话摆在用户面前，确认之后才真正
    // 发请求。警示放在请求之后，就等于把承诺写成事后通知。
    openKeyDialog('issue', null)
    return
  }
  saving.value = true
  try {
    const patch = buildPolicyPatch(form.value, targetPolicy)
    if (Object.keys(patch).length === 0) {
      ElMessage.info('没有改动，未提交')
      return
    }
    const result = await patchPolicy(targetPolicy.policy_id, patch)
    await invalidateAllKeyQueries()
    const affected = result.affected_key_count ?? sharedPolicyKeys.value.length
    if (affected >= 2) {
      ElMessage.success(`策略已更新，已对 ${affected} 把密钥生效`)
    } else {
      ElMessage.success(
        result.changed.length > 0 ? `已保存，变更字段：${result.changed.join('、')}` : '已保存',
      )
    }
    closeEditor()
  } catch (error) {
    ElMessage.error({
      message: errorText(error),
      duration: 8000,
      showClose: true,
    })
  } finally {
    saving.value = false
  }
}

// —— 「获取 Key」：警示态 →（确认请求）→ 展示态 ——

type KeyDialogMode = 'regenerate' | 'issue'

const keyDialogOpen = ref(false)
const keyDialogMode = ref<KeyDialogMode>('regenerate')
/** 重新生成的目标行；签发路径为 `null`（新 Key 的 id 要等响应回来才知道）。 */
const keyDialogTarget = ref<KeyActionTarget | null>(null)
/**
 * 响应里那串**唯一**的明文。
 *
 * 它是原文在本页唯一的副本：库里没有、列表接口也不会再给。关掉弹窗即置空——不写
 * storage、不进 URL、不留在别的 ref；想再用只能重新生成或重签一把。
 */
const keyDialogResult = ref<IssuedKeyData | null>(null)
const keyDialogLoading = ref(false)

function openKeyDialog(mode: KeyDialogMode, target: KeyActionTarget | null): void {
  keyDialogMode.value = mode
  keyDialogTarget.value = target
  keyDialogResult.value = null
  keyDialogOpen.value = true
}

/** 行内的「获取 Key / 重新生成」：重新生成当前这把（key_id / 配置 / 白名单都不变）。 */
function openGetKey(row: unknown): void {
  if (!isKeyActionTarget(row)) return
  openKeyDialog('regenerate', row)
}

function closeKeyDialog(): void {
  keyDialogOpen.value = false
  keyDialogTarget.value = null
  keyDialogResult.value = null
}

/**
 * 警示态点了确认：这时才发请求。
 *
 * 两种模式共用同一个弹窗与同一段「关掉就看不到」的流程；区别只在调哪个接口、以及成功后
 * 列表里该出现什么（签发多一行，重新生成是同一行换了凭证并出现过渡 Key）。
 */
async function confirmKeyDialog(): Promise<void> {
  if (keyDialogLoading.value) return
  keyDialogLoading.value = true
  try {
    if (keyDialogMode.value === 'issue') {
      const created =
        issueMode.value === 'reuse'
          ? await createKey({
              label: issueLabel.value,
              policy_id: selectedReusePolicyId.value,
            })
          : await createKey({
              label: issueLabel.value,
              policy: toPolicyInput(form.value),
            })
      // 失效后**等**刷新完成再切展示态：列表先跟上，用户关掉弹窗时看到的已经是新状态。
      await invalidateAllKeyQueries()
      closeEditor()
      keyDialogResult.value = created
      return
    }

    const target = keyDialogTarget.value
    if (target === null) return
    const regenerated = await regenerateKey(target.key_id)
    await invalidateAllKeyQueries()
    keyDialogResult.value = regenerated
  } catch (error) {
    // 失败时留在警示态：请求没成，没有任何不可挽回的事发生，用户关掉重试即可。
    ElMessage.error({
      message: errorText(error),
      duration: 8000,
      showClose: true,
    })
  } finally {
    keyDialogLoading.value = false
  }
}

// —— 提前作废过渡 Key ——

const pendingRevoke = ref<KeyActionTarget | null>(null)
const revokeOpen = ref(false)
const revoking = ref(false)

const revokeMessage = computed(() => {
  const key = pendingRevoke.value
  if (key === null || key.prev_key_masked === null) return ''
  // 后果说在前面：仍在使用旧 Key 的业务会立即失败，而且作废不能撤销——这句话必须在点
  // 「作废」之前被读到，而不是在失败之后才出现在错误提示里。
  return `确认让过渡 Key ${key.prev_key_masked} 立刻失效？仍在使用旧 Key 的业务会立即失败，且无法撤销。`
})

function askRevoke(row: unknown): void {
  if (!isKeyActionTarget(row) || row.prev_key_masked === null) return
  // 入口只在窗口内出现（模板里有 `transitionActive` 守着）；这里再挡一次，是为了不依赖
  // 「模板的条件恰好和这里一致」。窗口已关时作废没有任何可作废的东西。
  if (!transitionActive(row)) return
  pendingRevoke.value = row
  revokeOpen.value = true
}

async function confirmRevoke(): Promise<void> {
  const key = pendingRevoke.value
  if (key === null) return
  revoking.value = true
  try {
    const receipt = await revokePreviousKey(key.key_id)
    await invalidateAllKeyQueries()
    // `revoked=false` 是**幂等答案**而不是错误，且有两种成因：本来就没有过渡密钥，或者
    // 窗口已经到期 / 已经被作废过。两种对用户都是同一件事——没有可作废的东西了，所以
    // 一句 info 就够，不该红字，也不该让人以为操作失败。
    if (receipt.revoked) ElMessage.success('旧 Key 已作废')
    else ElMessage.info('这把 Key 已经没有可作废的过渡 Key')
    revokeOpen.value = false
    pendingRevoke.value = null
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    revoking.value = false
  }
}

/**
 * 「去调试台试用」：把这串交给检索页的请求层，然后跳过去。
 *
 * 除了内存里的 `lib/activeKey`，还要写进调试台读取的 `sessionStorage` 键：刷新调试台
 * 之后它得还在——否则「签发完顺手去试」这一步会在 F5 之后变回「请粘贴 Key」，
 * 而用户刚才明明拿到的就是这一串。
 */
function goToDebug(): void {
  const result = keyDialogResult.value
  if (result === null) return
  retrieveStore.selectKey({
    keyId: result.key_id,
    keyValue: result.key_plaintext,
    allowedKbIds: result.policy?.allowed_kb_ids ?? [],
  })
  writeRetrieveApiKey(result.key_plaintext)
  closeKeyDialog()
  void router.push('/retrieve')
}

// —— 删除 Key ——

const pendingDelete = ref<KeyActionTarget | null>(null)
const deleteOpen = ref(false)
const deleting = ref(false)

const deleteMessage = computed(() => {
  const key = pendingDelete.value
  if (key === null) return ''
  // 删的是凭证不是配置：说清楚这一区别，否则用户会担心「配置也没了」。
  return `确认删除《${keyLabel(key)}》（${key.key_masked}）？删掉后无法恢复，它的密钥配置会保留。`
})

function askDelete(row: unknown): void {
  if (!isKeyActionTarget(row)) return
  pendingDelete.value = row
  deleteOpen.value = true
}

async function confirmDelete(): Promise<void> {
  const key = pendingDelete.value
  if (key === null) return
  deleting.value = true
  try {
    await deleteKey(key.key_id)
    // 如果检索页正选着这把，清掉选择：留着一把已删除的 Key 只会让下一次检索拿到 20010，
    // 而那个码看起来像「Key 失效」，用户不会想到是自己刚删了它。
    if (retrieveStore.selectedKeyId === key.key_id) retrieveStore.clearKey()
    await invalidateAllKeyQueries()
    ElMessage.success('已删除这把 Key，配置已保留')
    deleteOpen.value = false
    pendingDelete.value = null
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    deleting.value = false
  }
}

// —— 「去改这把 Key 的配置」深链：`/keys?key_id=...` 直接打开它的编辑器 ——

/** 只自动打开一次：打开后清掉 query，避免刷新 / 返回时再次弹出同一个框。 */
let openedFromQuery = false

watch(
  [keys, () => route.query.key_id],
  () => {
    if (openedFromQuery) return
    const raw = route.query.key_id
    const keyId = Array.isArray(raw) ? raw[0] : raw
    if (typeof keyId !== 'string') return
    const key = keys.value.find((item) => item.key_id === keyId)
    if (key === undefined) return
    openedFromQuery = true
    openEdit(key)
    void router.replace({ path: '/keys' })
  },
  { immediate: true },
)
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="API Key" subtitle="管理数据面接入凭证、共享密钥策略与三本账限额">
      <template #actions>
        <el-button type="primary" data-testid="global-issue-btn" @click="openIssue">
          + 新建密钥
        </el-button>
      </template>
    </PageHeader>

    <!-- 顶部双视图切换 + 统计 -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div
        role="tablist"
        aria-label="密钥视图切换"
        class="inline-flex rounded-control border border-line bg-surface-muted p-0.5"
      >
        <button
          type="button"
          role="tab"
          :aria-selected="viewMode === 'grouped'"
          data-testid="view-mode-grouped"
          class="rounded-small px-3 py-1.5 text-xs font-medium transition-colors"
          :class="
            viewMode === 'grouped'
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="viewMode = 'grouped'"
        >
          按策略分组
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="viewMode === 'flat'"
          data-testid="view-mode-flat"
          class="rounded-small px-3 py-1.5 text-xs font-medium transition-colors"
          :class="
            viewMode === 'flat'
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="viewMode = 'flat'"
        >
          全部密钥
        </button>
      </div>

      <div class="flex flex-wrap items-center gap-3 text-xs text-muted">
        <span class="tabular-nums">共 {{ policyGroups.length }} 套策略 · {{ keys.length }} 把密钥</span>
        <span class="hidden sm:inline">·</span>
        <span>明文仅在签发或重新生成时展示一次</span>
      </div>
    </div>

    <!-- 视图一：按策略分组（默认） -->
    <div v-if="viewMode === 'grouped'" data-testid="grouped-view" class="space-y-4">
      <el-card v-if="policiesPending" shadow="never">
        <p class="py-6 text-center text-sm text-muted">正在读取策略与密钥列表…</p>
      </el-card>

      <div v-else-if="policiesError !== ''" role="alert" class="callout callout--fail">
        {{ policiesError }}
      </div>

      <el-card v-else-if="policyGroups.length === 0" shadow="never">
        <div class="py-10 text-center">
          <p class="text-[15px] font-semibold text-ink">还没有密钥策略</p>
          <p class="mt-1 text-xs text-muted">签发一把 API Key 后即可接入数据面接口或在调试台验证检索。</p>
          <el-button type="primary" class="!mt-5" @click="openIssue">签发新 Key</el-button>
        </div>
      </el-card>

      <el-card
        v-for="group in policyGroups"
        v-else
        :key="group.policy.policy_id"
        shadow="never"
        data-testid="policy-group-card"
      >
        <template #header>
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div class="min-w-0 flex-1 space-y-2">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-semibold text-ink">{{ group.policy.name }}</span>
                <span
                  v-if="group.key_count > 0"
                  data-testid="policy-key-count-badge"
                  class="inline-flex items-center rounded-full bg-accent-soft px-2 py-0.5 text-xs font-medium text-accent tabular-nums"
                >
                  {{ group.key_count }} 把密钥
                </span>
                <span
                  v-else
                  data-testid="policy-idle-badge"
                  class="inline-flex items-center rounded-full bg-surface-muted px-2 py-0.5 text-xs font-medium text-muted"
                >
                  空闲策略
                </span>
                <span class="rounded-full border border-line bg-surface-muted px-2 py-0.5 text-xs text-muted tabular-nums">
                  {{ group.policy.allowed_kb_ids.length }} 个知识库
                </span>
              </div>

              <div class="flex flex-wrap items-center gap-1.5 text-xs">
                <span
                  v-for="cap in policyCapabilityBadges(group.policy)"
                  :key="cap"
                  class="inline-flex items-center rounded-small border border-line/80 bg-surface-muted px-1.5 py-0.5 text-[11px] font-medium text-ink"
                >
                  {{ cap }}
                </span>
                <span v-if="policyCapabilityBadges(group.policy).length === 0" class="text-faint">
                  无授权能力
                </span>
                <span class="ml-1 text-muted tabular-nums">
                  {{ policyBriefSummary(group.policy) }}
                </span>
              </div>
            </div>

            <div class="flex shrink-0 flex-wrap items-center gap-2">
              <el-button
                type="primary"
                size="small"
                data-testid="quick-issue-btn"
                @click="openQuickIssue(group)"
              >
                + 签发新 Key
              </el-button>
              <el-button
                size="small"
                data-testid="edit-policy-btn"
                @click="openEditPolicy(group.policy)"
              >
                编辑策略
              </el-button>
              <el-tooltip
                content="仍有绑定密钥，请先删除该策略下的全部密钥"
                placement="top"
                :disabled="group.key_count === 0"
                :show-after="200"
              >
                <span>
                  <el-button
                    size="small"
                    type="danger"
                    plain
                    data-testid="delete-policy-btn"
                    :disabled="group.key_count > 0"
                    @click="askDeletePolicy(group)"
                  >
                    删除空闲策略
                  </el-button>
                </span>
              </el-tooltip>
            </div>
          </div>
        </template>

        <p
          v-if="group.key_count === 0"
          data-testid="policy-empty-hint"
          class="py-4 text-center text-xs text-muted"
        >
          当前策略下暂无密钥，点击右上角即可签发或删除此空闲策略
        </p>

        <ul v-else class="divide-y divide-line">
          <li
            v-for="item in group.keys"
            :key="item.key_id"
            data-testid="policy-key-row"
            class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-3 first:pt-1 last:pb-1"
          >
            <div class="flex min-w-0 flex-wrap items-center gap-2">
              <span class="text-sm font-medium text-ink">{{ keyLabel(item) }}</span>
              <code class="mono-tag">{{ item.key_masked }}</code>
              <span
                class="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium"
                :style="statusPillStyle(item.status)"
              >
                {{ keyStatusLabel(item.status) }}
              </span>
              <el-tooltip
                v-if="transitionActive(item)"
                :content="prevKeyTooltipOf(item)"
                placement="top"
                :show-after="200"
              >
                <span
                  data-testid="group-prev-key-badge"
                  class="inline-flex items-center gap-1 rounded-full bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
                >
                  过渡期中 ⓘ
                </span>
              </el-tooltip>
              <span class="text-xs text-faint tabular-nums">
                创建于 {{ formatCreatedAt(item.created_at) }}
              </span>
            </div>

            <div class="flex shrink-0 flex-wrap items-center gap-1">
              <el-button link type="primary" size="small" @click="openGetKey(item)">
                重新生成
              </el-button>
              <el-button
                v-if="transitionActive(item)"
                link
                type="primary"
                size="small"
                @click="askRevoke(item)"
              >
                吊销过渡
              </el-button>
              <RouterLink
                :to="`/usage/keys/${item.key_id}`"
                class="pressable rounded-small px-1.5 py-1 text-xs font-medium text-accent transition-colors duration-150 hover:bg-accent-soft"
              >
                用量
              </RouterLink>
              <el-button link type="danger" size="small" @click="askDelete(item)">删除</el-button>
            </div>
          </li>
        </ul>
      </el-card>
    </div>

    <!-- 视图二：全部密钥（扁平速查） -->
    <el-card v-else shadow="never" data-testid="flat-view">
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-3">
          <span class="th-label tabular-nums">共 {{ filteredKeys.length }} 把</span>
          <el-input
            v-model="flatSearch"
            data-testid="flat-search-input"
            clearable
            size="small"
            class="!w-64"
            placeholder="搜索备注名、密钥尾号或策略名…"
          />
        </div>
      </template>

      <p v-if="keysPending" class="py-6 text-center text-sm text-muted">正在读取 Key 列表…</p>
      <div v-else-if="keysError !== ''" role="alert" class="callout callout--fail">
        {{ keysError }}
      </div>

      <div v-else-if="keys.length === 0" class="py-10 text-center">
        <p class="text-[15px] font-semibold text-ink">还没有 Key</p>
        <p class="mt-1 text-xs text-muted">签发一把 API Key 后即可接入数据面接口或在调试台验证检索。</p>
        <el-button type="primary" class="!mt-5" @click="openIssue">签发新 Key</el-button>
      </div>

      <div v-else-if="filteredKeys.length === 0" class="py-8 text-center text-xs text-muted">
        没有匹配「{{ flatSearch }}」的密钥
      </div>

      <ul v-else class="divide-y divide-line">
        <li
          v-for="row in filteredKeys"
          :key="row.key_id"
          data-testid="flat-key-row"
          class="flex flex-wrap items-start justify-between gap-x-6 gap-y-3 py-4 first:pt-1 last:pb-1"
        >
          <div class="min-w-0 flex-1 space-y-2.5">
            <div class="flex flex-wrap items-center gap-2">
              <span class="text-sm font-semibold text-ink">{{ keyLabel(row) }}</span>
              <code class="mono-tag">{{ row.key_masked }}</code>
              <span
                class="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium"
                :style="statusPillStyle(row.status)"
              >
                {{ keyStatusLabel(row.status) }}
              </span>
              <button
                v-if="row.policy !== null"
                type="button"
                data-testid="flat-policy-pill"
                class="pressable inline-flex items-center rounded-full border border-line bg-surface-muted px-2 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft"
                @click="openEditPolicy(row.policy, row)"
              >
                策略：{{ row.policy.name }}
              </button>
              <el-tooltip
                v-if="transitionActive(row)"
                :content="prevKeyTooltipOf(row)"
                placement="top"
                :show-after="200"
              >
                <button
                  type="button"
                  class="pressable inline-flex h-5 w-5 items-center justify-center rounded-full text-xs text-indexing hover:bg-indexing-bg"
                  aria-label="过渡 Key 的可用情况"
                  data-testid="prev-key-hint"
                >ⓘ</button>
              </el-tooltip>
            </div>

            <div class="grid gap-2 text-xs sm:grid-cols-3">
              <div class="rounded-small border border-line/75 bg-surface-muted px-2.5 py-1.5">
                <p class="text-[11px] font-medium text-faint">检索策略</p>
                <p class="mt-0.5 text-ink tabular-nums">{{ keySpecGroups(row).strategy }}</p>
              </div>
              <div class="rounded-small border border-line/75 bg-surface-muted px-2.5 py-1.5">
                <p class="text-[11px] font-medium text-faint">授权能力</p>
                <p class="mt-0.5 text-ink">{{ keySpecGroups(row).capabilities }}</p>
              </div>
              <div class="rounded-small border border-line/75 bg-surface-muted px-2.5 py-1.5">
                <p class="text-[11px] font-medium text-faint">范围与限额</p>
                <p class="mt-0.5 text-ink tabular-nums">{{ keySpecGroups(row).scopeQuota }}</p>
              </div>
            </div>
          </div>

          <div class="flex shrink-0 flex-wrap items-center gap-1 pt-0.5">
            <el-button link type="primary" size="small" @click="openGetKey(row)">获取 Key</el-button>
            <el-button
              v-if="transitionActive(row)"
              link
              type="primary"
              size="small"
              @click="askRevoke(row)"
            >
              作废旧 Key
            </el-button>
            <el-button
              link
              type="primary"
              size="small"
              :disabled="row.policy === null"
              @click="openEdit(row)"
            >
              编辑配置
            </el-button>
            <RouterLink
              :to="`/usage/keys/${row.key_id}`"
              class="pressable rounded-small px-1.5 py-1 text-xs font-medium text-accent transition-colors duration-150 hover:bg-accent-soft"
            >
              用量
            </RouterLink>
            <el-button link type="danger" size="small" @click="askDelete(row)">删除 Key</el-button>
          </div>
        </li>
      </ul>
    </el-card>

    <!-- 策略卡片内：轻量一键签发新 Key 弹窗 -->
    <el-dialog
      v-model="quickIssueOpen"
      append-to-body
      title="在此策略下签发新 Key"
      width="480px"
      :close-on-click-modal="!quickIssuing"
      :close-on-press-escape="!quickIssuing"
      :show-close="!quickIssuing"
    >
      <div v-if="quickIssueGroup !== null" class="space-y-4">
        <div class="rounded-control border border-line bg-surface-muted p-3 text-xs space-y-1.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="font-semibold text-ink">{{ quickIssueGroup.policy.name }}</span>
            <span class="text-muted tabular-nums">
              {{ quickIssueGroup.policy.allowed_kb_ids.length }} 个知识库 · 已有 {{ quickIssueGroup.key_count }} 把 Key
            </span>
          </div>
          <p class="text-muted tabular-nums">
            {{ policyBriefSummary(quickIssueGroup.policy) }}
          </p>
          <div class="flex flex-wrap gap-1 pt-0.5">
            <span
              v-for="cap in policyCapabilityBadges(quickIssueGroup.policy)"
              :key="cap"
              class="rounded-small border border-line bg-surface px-1.5 py-0.5 text-[11px] text-ink"
            >
              {{ cap }}
            </span>
          </div>
        </div>

        <el-form label-position="top">
          <el-form-item label="Key 备注名（可选）">
            <el-input
              v-model="quickIssueLabel"
              data-testid="quick-issue-label-input"
              maxlength="128"
              show-word-limit
              placeholder="例如：生产节点 B / 预发环境"
            />
          </el-form-item>
        </el-form>

        <p class="text-xs text-muted">
          签发后将直接展示一次完整明文 Key，请当场复制保存；此 Key 独立享有策略中的单把限额。
        </p>
      </div>

      <template #footer>
        <div class="flex justify-end gap-2">
          <el-button :disabled="quickIssuing" @click="closeQuickIssue">取消</el-button>
          <el-button
            type="primary"
            data-testid="quick-issue-submit-btn"
            :loading="quickIssuing"
            @click="submitQuickIssue"
          >
            签发 Key
          </el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 签发 / 编辑策略：宽敞右侧抽屉，操作按钮置于默认插槽底部确保单测与实际渲染一致 -->
    <el-drawer
      v-model="editorOpen"
      append-to-body
      :title="editorTitle"
      size="min(740px, 94vw)"
      :close-on-click-modal="!saving"
      :close-on-press-escape="!saving"
      :show-close="!saving"
    >
      <div class="flex h-full flex-col">
        <div class="flex-1 space-y-4 overflow-y-auto pr-1">
          <!-- 新建模式：顶部切换「新建独立策略」vs「复用已有策略」 -->
          <template v-if="editingPolicy === null">
            <div
              role="tablist"
              aria-label="签发模式切换"
              class="inline-flex rounded-control border border-line bg-surface-muted p-0.5"
            >
              <button
                type="button"
                role="tab"
                :aria-selected="issueMode === 'new'"
                data-testid="issue-mode-new"
                class="rounded-small px-3 py-1.5 text-xs font-medium transition-colors"
                :class="
                  issueMode === 'new'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="issueMode = 'new'"
              >
                新建独立策略
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="issueMode === 'reuse'"
                data-testid="issue-mode-reuse"
                class="rounded-small px-3 py-1.5 text-xs font-medium transition-colors"
                :class="
                  issueMode === 'reuse'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="issueMode = 'reuse'"
              >
                复用已有策略
              </button>
            </div>

            <el-form label-position="top" class="!mb-1">
              <el-form-item label="备注名（可选）">
                <el-input
                  v-model="issueLabel"
                  data-testid="issue-label-input"
                  maxlength="128"
                  show-word-limit
                  placeholder="例如：集成 A"
                />
              </el-form-item>

              <el-form-item v-if="issueMode === 'reuse'" label="选择要复用的策略">
                <el-select
                  v-model="selectedReusePolicyId"
                  data-testid="reuse-policy-select"
                  class="w-full"
                  placeholder="请选择已有策略"
                >
                  <el-option
                    v-for="group in policyGroups"
                    :key="group.policy.policy_id"
                    :label="`${group.policy.name}（${group.key_count} 把密钥）`"
                    :value="group.policy.policy_id"
                  />
                </el-select>
              </el-form-item>
            </el-form>

            <!-- 复用已有策略：只读摘要预览 -->
            <div
              v-if="issueMode === 'reuse'"
              data-testid="reuse-policy-preview"
              class="panel space-y-2.5 p-4 text-xs"
            >
              <p v-if="policyGroups.length === 0" class="text-muted">
                当前还没有可复用的策略，请切换到「新建独立策略」创建第一套策略。
              </p>
              <template v-else-if="selectedReuseGroup !== null">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="text-sm font-semibold text-ink">
                    {{ selectedReuseGroup.policy.name }}
                  </span>
                  <span class="text-muted tabular-nums">
                    白名单 {{ selectedReuseGroup.policy.allowed_kb_ids.length }} 个知识库 · 已有
                    {{ selectedReuseGroup.key_count }} 把密钥
                  </span>
                </div>
                <p class="text-muted tabular-nums">
                  {{ policyBriefSummary(selectedReuseGroup.policy) }}
                </p>
                <div class="flex flex-wrap gap-1.5">
                  <span
                    v-for="cap in policyCapabilityBadges(selectedReuseGroup.policy)"
                    :key="cap"
                    class="rounded-small border border-line bg-surface-muted px-2 py-0.5 text-[11px] font-medium text-ink"
                  >
                    {{ cap }}
                  </span>
                </div>
                <p class="text-faint">
                  共用同一策略的每把 Key 各自独立享有策略限额；后续修改该策略将对全部绑定 Key 即时生效。
                </p>
              </template>
            </div>

            <KeyPolicyEditor
              v-else
              v-model="form"
              :kb-options="kbOptions"
              :plan="plan"
            />
          </template>

          <!-- 编辑已有策略模式 -->
          <template v-else>
            <div
              v-if="isSharedPolicy"
              role="alert"
              data-testid="shared-policy-warning"
              class="callout callout--warn text-xs leading-relaxed"
            >
              此策略正被 {{ sharedPolicyKeys.length }} 把密钥共用（{{ sharedKeySummaryText }}），保存后将对全部
              {{ sharedPolicyKeys.length }} 把密钥即时生效。
            </div>

            <p v-if="editingKey !== null" class="text-xs text-muted">
              正在编辑《{{ keyLabel(editingKey) }}》（<code class="mono-tag">{{ editingKey.key_masked }}</code>）所属策略
            </p>
            <p v-else class="text-xs text-muted">
              正在编辑策略《{{ editingPolicy.name }}》（当前绑定 {{ sharedPolicyKeys.length }} 把密钥）
            </p>

            <KeyPolicyEditor
              v-model="form"
              :kb-options="kbOptions"
              :plan="plan"
            />
          </template>
        </div>

        <div class="mt-4 flex shrink-0 justify-end gap-2 border-t border-line pt-4">
          <el-button :disabled="saving" @click="closeEditor">取消</el-button>
          <el-button type="primary" :disabled="!canSave" :loading="saving" @click="save">
            {{ editingPolicy === null ? '签发' : '保存配置' }}
          </el-button>
        </div>
      </div>
    </el-drawer>

    <!-- 删除 Key 二次确认 -->
    <ConfirmDialog
      v-model="deleteOpen"
      title="删除 API Key"
      :message="deleteMessage"
      confirm-text="删除"
      danger
      :loading="deleting"
      @confirm="confirmDelete"
    />

    <!-- 删除空闲策略二次确认 -->
    <ConfirmDialog
      v-model="deletePolicyOpen"
      title="删除空闲策略"
      :message="deletePolicyMessage"
      confirm-text="删除策略"
      danger
      :loading="deletingPolicy"
      @confirm="confirmDeletePolicy"
    />

    <!-- 作废过渡 Key 的轻确认：说清「在用旧 Key 的业务会立即失败、且无法撤销」 -->
    <ConfirmDialog
      v-model="revokeOpen"
      title="作废旧 Key"
      :message="revokeMessage"
      confirm-text="作废"
      danger
      :loading="revoking"
      @confirm="confirmRevoke"
    />

    <!--
      「获取 Key」的唯一出口：警示态 → 展示态。签发与重新生成共用这一个组件——
      两者的共同点（明文只显示这一次、关掉不再保存）必须由同一段流程来兑现。
    -->
    <OneTimeKeyDialog
      v-model="keyDialogOpen"
      :mode="keyDialogMode"
      :plaintext="keyDialogResult?.key_plaintext ?? null"
      :loading="keyDialogLoading"
      @cancel="closeKeyDialog"
      @confirm="confirmKeyDialog"
      @debug="goToDebug"
    />
  </section>
</template>
