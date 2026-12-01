<script setup lang="ts">
/**
 * 套餐管理页：列出全部套餐、编辑一档。
 *
 * 三处刻意的实现：
 *
 * 1. **保存是两步**：先 `PATCH ?dry_run=true` 拿影响面，若有影响再弹确认，用户点「确认」
 *    才发 `dry_run=false` 的真写请求；点取消则什么都不落库。
 * 2. **影响面的数字用 `count`**：后端 `sample` 最多只放 5 个名字，判定在 `utils/adminPlans.ts`。
 * 3. **授权位只勾选、不自由输入**：五个勾选框来自常量，保存时 `buildPlanPatch` 只发真的改了的位。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, h, reactive, ref } from 'vue'

import PageHeader from '../../components/PageHeader.vue'
import { useDryRunSave } from '../../composables/useDryRunSave'
import { PLANS_QUERY_KEY, fetchPlans, updatePlan } from '../../services/consoleAdmin'
import type {
  PlanData,
  PlanEditableFields,
  PlanImpact,
  PlanNumericField,
  PlanZeroableField,
} from '../../types/consoleAdmin'
import {
  PLAN_CAPABILITIES,
  PLAN_NUMBER_FIELDS,
  PLAN_ZEROABLE_FIELDS,
  buildPlanPatch,
  impactLines,
  shouldConfirm,
} from '../../utils/adminPlans'
import { formatDateTime } from '../../utils/datetime'
import { errorText } from '../../utils/errorText'

type AnyPlanQuotaKey = PlanNumericField | PlanZeroableField

interface QuotaItemMeta {
  readonly key: AnyPlanQuotaKey
  readonly label: string
  readonly short: string
  readonly unit: string
  readonly zeroable: boolean
}

interface QuotaSection {
  readonly id: string
  readonly title: string
  readonly hint?: string
  readonly fields: readonly QuotaItemMeta[]
}

const allFieldMap = new Map<AnyPlanQuotaKey, QuotaItemMeta>([
  ...PLAN_NUMBER_FIELDS.map(
    (f): [AnyPlanQuotaKey, QuotaItemMeta] => [
      f.key,
      { key: f.key, label: f.label, short: f.short, unit: f.unit, zeroable: false },
    ],
  ),
  ...PLAN_ZEROABLE_FIELDS.map(
    (f): [AnyPlanQuotaKey, QuotaItemMeta] => [
      f.key,
      { key: f.key, label: f.label, short: f.short, unit: f.unit, zeroable: true },
    ],
  ),
])

function pickFields(keys: readonly AnyPlanQuotaKey[]): QuotaItemMeta[] {
  return keys
    .map((key) => allFieldMap.get(key))
    .filter((item): item is QuotaItemMeta => item !== undefined)
}

/** 弹窗编辑的 3 个语义分组（覆盖全部 12 项数值字段）。 */
const DIALOG_QUOTA_SECTIONS: readonly QuotaSection[] = [
  {
    id: 'retrieve',
    title: '检索与调用限流',
    fields: pickFields(['retrieve_qps', 'retrieve_daily', 'max_top_k']),
  },
  {
    id: 'capacity',
    title: '知识库与容量上限',
    fields: pickFields([
      'max_kb',
      'max_kb_per_retrieve',
      'max_documents_per_kb',
      'max_tokens_per_kb',
      'chunk_daily_tokens',
    ]),
  },
  {
    id: 'processing',
    title: '重排与大模型限额',
    hint: '填 0 表示关闭或不额外封顶',
    fields: pickFields(['rerank_qps', 'rerank_daily', 'llm_qps', 'llm_daily']),
  },
]

/** 套餐对比卡片上的 3 组额度矩阵（覆盖全部 12 项，便于横向对比）。 */
const CARD_QUOTA_SECTIONS: readonly QuotaSection[] = [
  {
    id: 'throughput',
    title: '吞吐与检索',
    fields: pickFields(['retrieve_qps', 'retrieve_daily', 'max_top_k', 'rerank_qps', 'rerank_daily']),
  },
  {
    id: 'storage',
    title: '知识库容量',
    fields: pickFields(['max_kb', 'max_kb_per_retrieve', 'max_documents_per_kb', 'max_tokens_per_kb']),
  },
  {
    id: 'chunk-llm',
    title: '切块日额度与模型',
    fields: pickFields(['chunk_daily_tokens', 'llm_qps', 'llm_daily']),
  },
]

const queryClient = useQueryClient()
const plansQuery = useQuery({ queryKey: PLANS_QUERY_KEY, queryFn: fetchPlans })

const plans = computed(() => plansQuery.data.value?.plans ?? [])
const loading = computed(() => plansQuery.isPending.value)
const loadError = computed(() =>
  plansQuery.isError.value ? errorText(plansQuery.error.value) : '',
)

function editableOf(plan: PlanData): PlanEditableFields {
  return {
    name: plan.name,
    retrieve_allowed: plan.retrieve_allowed,
    rewrite_allowed: plan.rewrite_allowed,
    decompose_allowed: plan.decompose_allowed,
    research_allowed: plan.research_allowed,
    rerank_allowed: plan.rerank_allowed,
    retrieve_qps: plan.retrieve_qps,
    retrieve_daily: plan.retrieve_daily,
    rerank_qps: plan.rerank_qps,
    rerank_daily: plan.rerank_daily,
    llm_qps: plan.llm_qps,
    llm_daily: plan.llm_daily,
    max_top_k: plan.max_top_k,
    max_kb: plan.max_kb,
    max_kb_per_retrieve: plan.max_kb_per_retrieve,
    max_documents_per_kb: plan.max_documents_per_kb,
    max_tokens_per_kb: plan.max_tokens_per_kb,
    chunk_daily_tokens: plan.chunk_daily_tokens,
  }
}

function emptyDraft(): PlanEditableFields {
  return {
    name: '',
    retrieve_allowed: true,
    rewrite_allowed: false,
    decompose_allowed: false,
    research_allowed: false,
    rerank_allowed: false,
    retrieve_qps: 1,
    retrieve_daily: 1,
    rerank_qps: 0,
    rerank_daily: 0,
    llm_qps: 0,
    llm_daily: 0,
    max_top_k: 0,
    max_kb: 1,
    max_kb_per_retrieve: 1,
    max_documents_per_kb: 1,
    max_tokens_per_kb: 30_000,
    chunk_daily_tokens: 300_000,
  }
}

const draft = reactive<PlanEditableFields>(emptyDraft())
const editingPlan = ref<PlanData | null>(null)
const dialogVisible = ref(false)

const { saving, save: runDryRunSave } = useDryRunSave<PlanImpact>({
  formatImpact: (impact) => {
    if (!shouldConfirm(impact)) return null
    return {
      title: '保存前确认影响面',
      message: h('div', { class: 'text-sm leading-6' }, [
        ...impactLines(impact).map((line) => h('p', line)),
        h('p', { class: 'mt-2 text-muted' }, '确认后才会真正落库；取消不会写入。'),
      ]),
    }
  },
})

function openEdit(plan: PlanData): void {
  Object.assign(draft, editableOf(plan))
  editingPlan.value = plan
  dialogVisible.value = true
}

function formatQuotaNumber(value: number): string {
  return value.toLocaleString('zh-CN')
}

async function save(): Promise<void> {
  const plan = editingPlan.value
  if (plan === null) return

  if (draft.name.trim() === '') {
    ElMessage.warning('套餐名不能为空')
    return
  }
  for (const field of PLAN_NUMBER_FIELDS) {
    const value = draft[field.key]
    if (!Number.isInteger(value) || value < 1) {
      ElMessage.warning(`${field.label}必须是 ≥ 1 的整数（单位：${field.unit}）`)
      return
    }
  }
  for (const field of PLAN_ZEROABLE_FIELDS) {
    const value = draft[field.key]
    if (!Number.isInteger(value) || value < 0) {
      ElMessage.warning(`${field.label}必须是 ≥ 0 的整数（0 = 关闭 / 不额外封顶）`)
      return
    }
  }

  const patch = buildPlanPatch(editableOf(plan), draft)
  if (Object.keys(patch).length === 0) {
    ElMessage.info('没有改动，未发送请求')
    return
  }

  const outcome = await runDryRunSave((dryRun) => updatePlan(plan.plan_id, patch, dryRun))
  if (outcome.status === 'failed') {
    ElMessage.error(errorText(outcome.error))
    return
  }
  if (outcome.status === 'cancelled') return

  ElMessage.success('已保存：下一次读取即按新配置判定')
  dialogVisible.value = false
  await queryClient.invalidateQueries({ queryKey: PLANS_QUERY_KEY })
}

async function refresh(): Promise<void> {
  await plansQuery.refetch()
}
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="套餐管理" subtitle="对比并维护各档位套餐的能力授权与容量、吞吐上限。">
      <template #badge>
        <span
          v-if="plans.length > 0"
          class="whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2.5 py-0.5 text-xs tabular-nums text-muted"
        >
          {{ plans.length }} 档套餐
        </span>
      </template>
      <template #actions>
        <el-button size="small" :loading="plansQuery.isFetching.value" @click="refresh">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <!-- 加载骨架 -->
    <div v-if="loading" class="grid gap-4 lg:grid-cols-2 xl:grid-cols-3">
      <div v-for="n in 3" :key="n" class="card card-body space-y-4">
        <div class="flex items-start justify-between gap-2">
          <div class="space-y-2">
            <div class="h-5 w-28 animate-pulse rounded bg-surface-sunken" />
            <div class="h-3.5 w-20 animate-pulse rounded bg-surface-sunken" />
          </div>
          <div class="h-7 w-14 animate-pulse rounded bg-surface-sunken" />
        </div>
        <div class="flex flex-wrap gap-1.5">
          <div v-for="k in 5" :key="k" class="h-6 w-20 animate-pulse rounded-pill bg-surface-sunken" />
        </div>
        <div class="space-y-2 border-t border-line pt-4">
          <div v-for="r in 6" :key="r" class="h-4 w-full animate-pulse rounded bg-surface-sunken" />
        </div>
      </div>
    </div>

    <div v-else-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
      <p>套餐列表读取失败：{{ loadError }}</p>
      <el-button size="small" @click="refresh">重试</el-button>
    </div>

    <div v-else-if="plans.length === 0" class="card card-body py-12 text-center">
      <p class="text-[15px] font-semibold text-ink">还没有套餐</p>
    </div>

    <!-- 套餐对比卡片网格 -->
    <div v-else class="grid gap-4 lg:grid-cols-2 xl:grid-cols-3">
      <article
        v-for="plan in plans"
        :key="plan.plan_id"
        class="card card-body flex flex-col justify-between gap-5"
      >
        <div class="space-y-5">
          <!-- 头部：套餐名 + code 胶囊 + 更新时间 + 编辑 -->
          <header class="flex items-start justify-between gap-3 border-b border-line/70 pb-4">
            <div class="min-w-0 space-y-1.5">
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="text-[17px] font-semibold tracking-[-0.01em] text-ink">
                  {{ plan.name }}
                </h2>
                <span class="mono-tag whitespace-nowrap">{{ plan.code }}</span>
              </div>
              <p class="text-xs tabular-nums text-faint">
                更新于 {{ formatDateTime(plan.updated_at) }}
              </p>
            </div>
            <el-button size="small" class="shrink-0" @click="openEdit(plan)">编辑</el-button>
          </header>

          <!-- 授权能力：5 项明晰开/关状态，绝不折行 -->
          <div class="space-y-2">
            <p class="text-[12px] font-medium text-muted">授权能力</p>
            <div class="flex flex-wrap gap-1.5">
              <span
                v-for="capability in PLAN_CAPABILITIES"
                :key="capability.key"
                class="inline-flex items-center gap-1.5 whitespace-nowrap rounded-pill border px-2.5 py-0.5 text-xs font-medium"
                :class="
                  plan[capability.key]
                    ? 'border-ok-border bg-ok-bg text-ok'
                    : 'border-line bg-unknown-bg text-muted'
                "
              >
                <span
                  class="h-1.5 w-1.5 shrink-0 rounded-full"
                  :class="plan[capability.key] ? 'bg-ok' : 'bg-faint/60'"
                  aria-hidden="true"
                />
                {{ capability.label }}
              </span>
            </div>
          </div>

          <!-- 额度矩阵：3 组紧凑微区块，右对齐千分位 -->
          <div class="space-y-4">
            <div
              v-for="section in CARD_QUOTA_SECTIONS"
              :key="section.id"
              class="rounded-control border border-line/70 bg-surface-muted/60 px-3.5 py-3"
            >
              <p class="mb-2 text-[11px] font-semibold tracking-wide text-muted">
                {{ section.title }}
              </p>
              <dl class="space-y-1.5 text-[13px]">
                <div
                  v-for="field in section.fields"
                  :key="field.key"
                  class="flex items-baseline justify-between gap-3"
                >
                  <dt class="truncate text-muted" :title="field.label">{{ field.label }}</dt>
                  <dd class="shrink-0 whitespace-nowrap tabular-nums">
                    <template v-if="field.zeroable && plan[field.key] === 0">
                      <span class="text-xs text-faint">关闭 / 0</span>
                    </template>
                    <template v-else>
                      <span class="font-medium text-ink">
                        {{ formatQuotaNumber(plan[field.key]) }}
                      </span>
                      <span class="ml-1 text-[11px] text-faint">{{ field.unit }}</span>
                    </template>
                  </dd>
                </div>
              </dl>
            </div>
          </div>
        </div>
      </article>
    </div>

    <!-- 编辑套餐弹窗：扩宽至 min(760px, 94vw)，全宽上标签下输入框，9 位数完整无裁切 -->
    <el-dialog
      v-model="dialogVisible"
      append-to-body
      title="编辑套餐"
      width="min(760px, 94vw)"
      :close-on-click-modal="false"
    >
      <div class="space-y-6 text-sm">
        <!-- 基础信息 -->
        <div class="grid gap-4 sm:grid-cols-2">
          <div class="flex flex-col gap-1.5">
            <span class="field-label">套餐标识（只读）</span>
            <div
              class="flex h-9 items-center rounded-control border border-line bg-surface-sunken px-3 font-mono text-[13px] text-muted"
            >
              {{ editingPlan?.code ?? '—' }}
            </div>
          </div>

          <label class="flex flex-col gap-1.5">
            <span class="field-label">套餐名</span>
            <el-input v-model="draft.name" maxlength="128" placeholder="请输入套餐名称" />
          </label>
        </div>

        <!-- 授权能力 -->
        <div class="space-y-2.5 border-t border-line/70 pt-5">
          <p class="text-[13px] font-semibold text-ink">授权能力</p>
          <div class="grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3">
            <el-checkbox
              v-for="capability in PLAN_CAPABILITIES"
              :key="capability.key"
              v-model="draft[capability.key]"
              class="!mr-0"
            >
              <span class="whitespace-nowrap">{{ capability.label }}</span>
            </el-checkbox>
          </div>
        </div>

        <!-- 3 组数值额度 -->
        <div
          v-for="section in DIALOG_QUOTA_SECTIONS"
          :key="section.id"
          class="space-y-3 border-t border-line/70 pt-5"
        >
          <div class="flex flex-wrap items-baseline justify-between gap-2">
            <p class="text-[13px] font-semibold text-ink">{{ section.title }}</p>
            <span v-if="section.hint" class="text-xs text-muted">{{ section.hint }}</span>
          </div>
          <div class="grid gap-4 sm:grid-cols-2">
            <label
              v-for="field in section.fields"
              :key="field.key"
              class="flex flex-col gap-1.5"
            >
              <span class="field-label">
                {{ field.label }}
                <span class="text-faint">({{ field.unit }})</span>
              </span>
              <el-input-number
                v-model="draft[field.key]"
                :min="field.zeroable ? 0 : 1"
                :step="1"
                controls-position="right"
                class="!w-full"
              />
            </label>
          </div>
        </div>
      </div>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </section>
</template>
