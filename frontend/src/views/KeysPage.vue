<script setup lang="ts">
/**
 * `/keys`：本租户的密钥策略分组视图（可展开/收起 + 即时搜索）+ 签发（新建独立策略 / 复用已有策略）
 * + 重新生成 + 提前作废过渡 Key + 编辑共享策略（含影响警示）+ 删除空闲策略。
 *
 * 三条与安全相关的取舍（issue #92，ADR-0004 修订版）：
 * - 列表里只有打码形态，原文只在签发 / 重新生成那一刻的弹窗里展示一次；
 * - 重新生成 ≠ 签发：前者给同一把 Key 换凭证（旧明文进入 24h 过渡期），后者是新增一把；
 * - 过渡 Key 提示与作废入口的判据是 `prev_key_expires_at > now`，不是 `prev_key_masked !== null`。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ConfirmDialog from '../components/ConfirmDialog.vue'
import InfoHint from '../components/InfoHint.vue'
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

const KEY_SECURITY_HINT =
  'API Key 明文仅在签发或重新生成时展示一次，系统仅保存哈希值，关闭弹窗后无法再次查看。'
const REUSE_POLICY_HINT =
  '共用同一策略的每把 Key 各自独立享有策略限额；后续修改该策略将对全部绑定 Key 即时生效。'

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    const base = error.code === -1 ? error.message : `${error.message}（业务码 ${error.code}）`
    if (error.code === 20015 && error.backendMsg !== '') return `${base}：${error.backendMsg}`
    return base
  }
  return error instanceof Error ? error.message : String(error)
}

async function invalidateAllKeyQueries(): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: KEYS_QUERY_KEY })
  await queryClient.invalidateQueries({ queryKey: KEY_POLICIES_QUERY_KEY })
}

// —— 读：我的套餐 / 知识库树 / 策略分组 / Key 列表 ——

const meQuery = useQuery({
  queryKey: CONSOLE_ME_QUERY_KEY,
  queryFn: fetchMe,
  retry: false,
})
const plan = computed(() => meQuery.data.value?.plan ?? null)

const treeQuery = useQuery({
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

const totalKeyCount = computed(() =>
  policyGroups.value.reduce((sum, g) => sum + g.key_count, 0),
)

// —— 搜索与策略卡片展开/收起 ——

const searchQuery = ref('')
const expandedPolicyIds = ref<Set<string>>(new Set())
const hasInitializedExpand = ref(false)

watch(
  policyGroups,
  (groups) => {
    if (hasInitializedExpand.value || groups.length === 0) return
    hasInitializedExpand.value = true
    const next = new Set<string>()
    const withKeys = groups.filter((g) => g.key_count > 0)
    if (groups.length <= 2) {
      for (const g of withKeys) next.add(g.policy.policy_id)
    } else if (withKeys.length > 0) {
      next.add(withKeys[0].policy.policy_id)
    }
    expandedPolicyIds.value = next
  },
  { immediate: true },
)

const isSearching = computed(() => searchQuery.value.trim() !== '')

const filteredGroups = computed<KeyPolicyGroupData[]>(() => {
  const kw = searchQuery.value.trim().toLowerCase()
  if (kw === '') return policyGroups.value
  const result: KeyPolicyGroupData[] = []
  for (const group of policyGroups.value) {
    if (group.policy.name.toLowerCase().includes(kw)) {
      result.push(group)
      continue
    }
    const matchedKeys = group.keys.filter((item) => {
      const label = (item.label ?? '').toLowerCase()
      return label.includes(kw) || item.key_masked.toLowerCase().includes(kw)
    })
    if (matchedKeys.length > 0) {
      result.push({ ...group, keys: matchedKeys })
    }
  }
  return result
})

const expandableGroups = computed(() =>
  filteredGroups.value.filter((g) => g.keys.length > 0),
)

const allExpanded = computed(
  () =>
    expandableGroups.value.length > 0 &&
    expandableGroups.value.every((g) => expandedPolicyIds.value.has(g.policy.policy_id)),
)

function isGroupExpanded(group: KeyPolicyGroupData): boolean {
  if (group.keys.length === 0) return false
  if (isSearching.value) return true
  return expandedPolicyIds.value.has(group.policy.policy_id)
}

function toggleGroup(policyId: string): void {
  const next = new Set(expandedPolicyIds.value)
  if (next.has(policyId)) next.delete(policyId)
  else next.add(policyId)
  expandedPolicyIds.value = next
}

function expandPolicy(policyId: string): void {
  if (expandedPolicyIds.value.has(policyId)) return
  const next = new Set(expandedPolicyIds.value)
  next.add(policyId)
  expandedPolicyIds.value = next
}

function toggleAllGroups(): void {
  if (allExpanded.value) {
    expandedPolicyIds.value = new Set()
    return
  }
  const next = new Set(expandedPolicyIds.value)
  for (const g of expandableGroups.value) next.add(g.policy.policy_id)
  expandedPolicyIds.value = next
}

// —— 行数据与策略摘要辅助 ——

type KeyActionTarget = Pick<
  KeyData,
  'key_id' | 'label' | 'key_masked' | 'status' | 'prev_key_masked' | 'prev_key_expires_at' | 'rotated_at'
>

function isKeyActionTarget(row: unknown): row is KeyActionTarget {
  return (
    typeof row === 'object' &&
    row !== null &&
    'key_id' in row &&
    'key_masked' in row &&
    'status' in row
  )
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
  const parts = [
    policy.retrieval_mode,
    `top_k ${policy.retrieval_top_k}`,
    `${policy.allowed_kb_ids.length} 个知识库`,
    `${policy.retrieve_qps} QPS / ${policy.retrieve_daily} 日限`,
  ]
  const caps = policyCapabilityBadges(policy)
  if (caps.length > 0) parts.push(caps.join(' / '))
  return parts.join(' · ')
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
 * 判据是 `prev_key_expires_at > now`，不是 `prev_key_masked !== null`。
 */
function transitionActive(row: Pick<KeyActionTarget, 'prev_key_expires_at'>): boolean {
  return isTransitionActive(row.prev_key_expires_at, Date.now())
}

function prevKeyTooltipOf(row: Pick<KeyActionTarget, 'prev_key_masked' | 'prev_key_expires_at'>): string {
  if (row.prev_key_masked === null) return ''
  return prevKeyTooltip(row.prev_key_masked, row.prev_key_expires_at, Date.now())
}

// —— 策略卡片内：轻量「+ 签发 Key」单字段弹窗 ——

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
    expandPolicy(group.policy.policy_id)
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

const editingPolicy = ref<KeyPolicyData | null>(null)
const editorOpen = ref(false)
const issueMode = ref<IssueMode>('new')
const selectedReusePolicyId = ref('')
const issueLabel = ref('')
const saving = ref(false)
const form = ref<PolicyForm>(newPolicyForm())

const selectedReuseGroup = computed<KeyPolicyGroupData | null>(
  () => policyGroups.value.find((g) => g.policy.policy_id === selectedReusePolicyId.value) ?? null,
)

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
  editingPolicy.value = null
  issueMode.value = 'new'
  selectedReusePolicyId.value = policyGroups.value[0]?.policy.policy_id ?? ''
  issueLabel.value = ''
  form.value = newPolicyForm()
  editorOpen.value = true
}

function openEditPolicy(policy: KeyPolicyData): void {
  editingPolicy.value = policy
  form.value = policyFormFrom(policy)
  editorOpen.value = true
}

const editorTitle = computed(() =>
  editingPolicy.value === null ? '签发 API Key' : `编辑策略 · ${editingPolicy.value.name}`,
)

function closeEditor(): void {
  editorOpen.value = false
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
const keyDialogTarget = ref<KeyActionTarget | null>(null)
const keyDialogResult = ref<IssuedKeyData | null>(null)
const keyDialogLoading = ref(false)

function openKeyDialog(mode: KeyDialogMode, target: KeyActionTarget | null): void {
  keyDialogMode.value = mode
  keyDialogTarget.value = target
  keyDialogResult.value = null
  keyDialogOpen.value = true
}

function openGetKey(row: unknown): void {
  if (!isKeyActionTarget(row)) return
  openKeyDialog('regenerate', row)
}

function closeKeyDialog(): void {
  keyDialogOpen.value = false
  keyDialogTarget.value = null
  keyDialogResult.value = null
}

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
      await invalidateAllKeyQueries()
      if (created.policy !== null) expandPolicy(created.policy.policy_id)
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
  return `确认让过渡 Key ${key.prev_key_masked} 立刻失效？仍在使用旧 Key 的业务会立即失败，且无法撤销。`
})

function askRevoke(row: unknown): void {
  if (!isKeyActionTarget(row) || row.prev_key_masked === null) return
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

/** 「去调试台试用」：把明文写进调试台读取的 sessionStorage 键并跳转。 */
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
  return `确认删除《${keyLabel(key)}》（${key.key_masked}）？删掉后无法恢复，所属策略会保留。`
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

// —— 深链 `/keys?key_id=...` 直接打开所属策略编辑器 ——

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
    if (key.policy === null) {
      ElMessage.warning('这把 Key 没有可编辑的密钥配置（配置可能已被删除），请重新签发一把')
    } else {
      openEditPolicy(key.policy)
    }
    void router.replace({ path: '/keys' })
  },
  { immediate: true },
)
</script>

<template>
  <section class="space-y-5">
    <PageHeader title="API Key">
      <template #actions>
        <el-button type="primary" data-testid="global-issue-btn" @click="openIssue">
          + 新建密钥
        </el-button>
      </template>
    </PageHeader>

    <!-- 顶部精简工具栏：统计 + ⓘ + 搜索 + 展开/收起全部 -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-1.5 text-xs text-muted">
        <span class="tabular-nums">共 {{ policyGroups.length }} 套策略 · {{ totalKeyCount }} 把密钥</span>
        <InfoHint :text="KEY_SECURITY_HINT" label="密钥安全说明" :max-width="300" />
      </div>

      <div class="flex items-center gap-2">
        <button
          v-if="expandableGroups.length >= 2 && !isSearching"
          type="button"
          data-testid="toggle-all-groups-btn"
          class="pressable rounded-small px-2 py-1 text-xs font-medium text-muted transition-colors hover:bg-surface-muted hover:text-ink"
          @click="toggleAllGroups"
        >
          {{ allExpanded ? '全部收起' : '全部展开' }}
        </button>
        <el-input
          v-model="searchQuery"
          data-testid="keys-search-input"
          clearable
          size="small"
          class="!w-56"
          placeholder="搜索策略名、备注或尾号…"
        />
      </div>
    </div>

    <!-- 按策略分组（唯一视图，卡片可展开/收起） -->
    <div data-testid="grouped-view" class="space-y-3">
      <el-card v-if="policiesPending" shadow="never">
        <p class="py-6 text-center text-sm text-muted">正在读取策略与密钥…</p>
      </el-card>

      <div v-else-if="policiesError !== ''" role="alert" class="callout callout--fail">
        {{ policiesError }}
      </div>

      <el-card v-else-if="policyGroups.length === 0" shadow="never">
        <div class="py-10 text-center">
          <p class="text-[15px] font-semibold text-ink">还没有密钥策略</p>
          <el-button type="primary" class="!mt-4" @click="openIssue">签发新 Key</el-button>
        </div>
      </el-card>

      <el-card v-else-if="filteredGroups.length === 0" shadow="never">
        <p class="py-8 text-center text-xs text-muted">
          没有匹配「{{ searchQuery }}」的策略或密钥
        </p>
      </el-card>

      <article
        v-for="group in filteredGroups"
        v-else
        :key="group.policy.policy_id"
        data-testid="policy-group-card"
        class="panel overflow-hidden transition-colors"
      >
        <!-- 卡片头：整行可点击展开/收起（有 Key 时） -->
        <div
          data-testid="policy-group-header"
          class="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5 transition-colors"
          :class="
            group.keys.length > 0
              ? 'cursor-pointer select-none hover:bg-surface-muted/40'
              : ''
          "
          @click="group.keys.length > 0 && toggleGroup(group.policy.policy_id)"
        >
          <div class="flex min-w-0 flex-1 items-start gap-2.5">
            <button
              v-if="group.keys.length > 0"
              type="button"
              data-testid="policy-group-toggle"
              :aria-expanded="isGroupExpanded(group)"
              :aria-label="isGroupExpanded(group) ? '收起密钥列表' : '展开密钥列表'"
              class="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-small text-muted transition-colors hover:bg-surface-muted hover:text-ink"
              @click.stop="toggleGroup(group.policy.policy_id)"
            >
              <svg
                class="policy-chevron h-3.5 w-3.5"
                :class="{ 'is-open': isGroupExpanded(group) }"
                viewBox="0 0 16 16"
                fill="none"
                aria-hidden="true"
              >
                <path
                  d="M6 3.5L10.5 8L6 12.5"
                  stroke="currentColor"
                  stroke-width="1.6"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </button>
            <span v-else class="mt-0.5 inline-block h-5 w-5 shrink-0" aria-hidden="true" />

            <div class="min-w-0 flex-1 space-y-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-semibold text-ink">{{ group.policy.name }}</span>
                <span
                  v-if="group.key_count > 0"
                  data-testid="policy-key-count-badge"
                  class="inline-flex items-center rounded-full bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent tabular-nums"
                >
                  {{ group.key_count }} 把 Key
                </span>
                <span
                  v-else
                  data-testid="policy-idle-badge"
                  class="inline-flex items-center rounded-full bg-surface-muted px-2 py-0.5 text-[11px] font-medium text-muted"
                >
                  空闲
                </span>
              </div>

              <p class="truncate text-xs text-muted tabular-nums">
                {{ policyBriefSummary(group.policy) }}
              </p>
            </div>
          </div>

          <div class="flex shrink-0 items-center gap-1.5" @click.stop>
            <el-button
              type="primary"
              size="small"
              data-testid="quick-issue-btn"
              @click="openQuickIssue(group)"
            >
              + 签发 Key
            </el-button>
            <el-button
              size="small"
              data-testid="edit-policy-btn"
              @click="openEditPolicy(group.policy)"
            >
              编辑
            </el-button>
            <el-button
              v-if="group.key_count === 0"
              size="small"
              type="danger"
              plain
              data-testid="delete-policy-btn"
              @click="askDeletePolicy(group)"
            >
              删除
            </el-button>
          </div>
        </div>

        <!-- 可折叠密钥列表 -->
        <div
          v-if="group.keys.length > 0"
          data-testid="policy-keys-collapse"
          class="policy-collapse"
          :class="{ 'is-open': isGroupExpanded(group) }"
          :aria-hidden="!isGroupExpanded(group)"
        >
          <div class="policy-collapse__inner">
            <ul class="divide-y divide-line border-t border-line/80 bg-surface-muted/20 px-4">
              <li
                v-for="item in group.keys"
                :key="item.key_id"
                data-testid="policy-key-row"
                class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-2.5 pl-7 transition-colors hover:bg-surface-muted/50"
              >
                <div class="flex min-w-0 flex-wrap items-center gap-2">
                  <span class="text-sm font-medium text-ink">{{ keyLabel(item) }}</span>
                  <code class="mono-tag">{{ item.key_masked }}</code>
                  <span
                    class="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium"
                    :style="statusPillStyle(item.status)"
                  >
                    {{ keyStatusLabel(item.status) }}
                  </span>
                  <span
                    v-if="transitionActive(item)"
                    data-testid="group-prev-key-badge"
                    class="inline-flex items-center gap-1 rounded-full bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
                  >
                    过渡期
                    <InfoHint
                      :text="prevKeyTooltipOf(item)"
                      label="过渡 Key 的可用情况"
                      :max-width="280"
                    />
                  </span>
                  <span class="text-xs text-faint tabular-nums">
                    {{ formatCreatedAt(item.created_at) }}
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
                  <el-button link type="danger" size="small" @click="askDelete(item)">
                    删除
                  </el-button>
                </div>
              </li>
            </ul>
          </div>
        </div>
      </article>
    </div>

    <!-- 策略卡片内：轻量一键签发新 Key 弹窗 -->
    <el-dialog
      v-model="quickIssueOpen"
      append-to-body
      title="在此策略下签发新 Key"
      width="440px"
      :close-on-click-modal="!quickIssuing"
      :close-on-press-escape="!quickIssuing"
      :show-close="!quickIssuing"
    >
      <div v-if="quickIssueGroup !== null" class="space-y-4">
        <div class="rounded-control border border-line bg-surface-muted px-3 py-2.5 text-xs">
          <div class="flex items-center justify-between gap-2">
            <span class="font-semibold text-ink">{{ quickIssueGroup.policy.name }}</span>
            <span class="text-muted tabular-nums">已有 {{ quickIssueGroup.key_count }} 把 Key</span>
          </div>
          <p class="mt-1 truncate text-muted tabular-nums">
            {{ policyBriefSummary(quickIssueGroup.policy) }}
          </p>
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

    <!-- 签发 / 编辑策略抽屉 -->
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
          <!-- 新建模式：切换「新建独立策略」vs「复用已有策略」 -->
          <template v-if="editingPolicy === null">
            <div class="flex items-center gap-2">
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
              <InfoHint
                v-if="issueMode === 'reuse'"
                :text="REUSE_POLICY_HINT"
                label="复用策略说明"
                :max-width="300"
              />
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

              <el-form-item v-if="issueMode === 'reuse'" label="选择已有策略">
                <el-select
                  v-model="selectedReusePolicyId"
                  data-testid="reuse-policy-select"
                  class="w-full"
                  placeholder="请选择已有策略"
                >
                  <el-option
                    v-for="group in policyGroups"
                    :key="group.policy.policy_id"
                    :label="`${group.policy.name}（${group.key_count} 把 Key）`"
                    :value="group.policy.policy_id"
                  />
                </el-select>
              </el-form-item>
            </el-form>

            <!-- 复用已有策略：紧凑只读摘要 -->
            <div
              v-if="issueMode === 'reuse'"
              data-testid="reuse-policy-preview"
              class="panel space-y-2 p-3.5 text-xs"
            >
              <p v-if="policyGroups.length === 0" class="text-muted">
                暂无可复用策略，请先新建独立策略。
              </p>
              <template v-else-if="selectedReuseGroup !== null">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="text-sm font-semibold text-ink">
                    {{ selectedReuseGroup.policy.name }}
                  </span>
                  <span class="text-muted tabular-nums">
                    已有 {{ selectedReuseGroup.key_count }} 把 Key
                  </span>
                </div>
                <p class="text-muted tabular-nums">
                  {{ policyBriefSummary(selectedReuseGroup.policy) }}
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

    <!-- 作废过渡 Key 确认 -->
    <ConfirmDialog
      v-model="revokeOpen"
      title="作废旧 Key"
      :message="revokeMessage"
      confirm-text="作废"
      danger
      :loading="revoking"
      @confirm="confirmRevoke"
    />

    <!-- 一次性明文 Key 弹窗 -->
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

<style scoped>
.policy-chevron {
  transition: transform 200ms cubic-bezier(0.23, 1, 0.32, 1);
}

.policy-chevron.is-open {
  transform: rotate(90deg);
}

.policy-collapse {
  display: grid;
  grid-template-rows: 0fr;
  opacity: 0;
  transition:
    grid-template-rows 220ms cubic-bezier(0.23, 1, 0.32, 1),
    opacity 180ms ease-out;
}

.policy-collapse.is-open {
  grid-template-rows: 1fr;
  opacity: 1;
}

.policy-collapse__inner {
  overflow: hidden;
  min-height: 0;
}

@media (prefers-reduced-motion: reduce) {
  .policy-chevron,
  .policy-collapse {
    transition: none;
  }
}
</style>
