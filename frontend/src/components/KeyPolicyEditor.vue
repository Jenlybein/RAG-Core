<script setup lang="ts">
/**
 * 密钥配置编辑器：五组字段（范围 / 五个授权位 / 三本账额度 / 三项直参数 / 形状）。
 *
 * 职责边界：只渲染表单并修改父级传入的 `form` 对象；校验与保存由 `KeysPage.vue`
 * 调 `keyService` 完成，判定逻辑来自 `utils/keyPolicy.ts`。
 */
import { ElMessage } from 'element-plus'
import { computed } from 'vue'

import InfoHint from './InfoHint.vue'
import type { ConsolePlanSnapshot } from '../types/console'
import {
  DECOMPOSE_MAX_SUB_QUERIES_MAX,
  DECOMPOSE_MAX_SUB_QUERIES_MIN,
  DECOMPOSE_PER_SUB_TOP_K_MAX,
  DECOMPOSE_PER_SUB_TOP_K_MIN,
  MAX_UNIT_CHARS_DEFAULT,
  MAX_UNIT_CHARS_MAX,
  MAX_UNIT_CHARS_MIN,
  PARAM_PRESETS,
  POLICY_CAPABILITY_FIELDS,
  RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
  RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX,
  RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN,
  RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
  RESEARCH_MAX_FOLLOWUP_QUERIES_MAX,
  RESEARCH_MAX_FOLLOWUP_QUERIES_MIN,
  RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
  RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX,
  RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN,
  RESEARCH_MAX_MODEL_CALLS_DEFAULT,
  RESEARCH_MAX_MODEL_CALLS_MAX,
  RESEARCH_MAX_MODEL_CALLS_MIN,
  RESEARCH_MAX_POINTS_DEFAULT,
  RESEARCH_MAX_POINTS_MAX,
  RESEARCH_MAX_POINTS_MIN,
  RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
  RESEARCH_STAGE_BUDGET_SECONDS_MAX,
  RESEARCH_STAGE_BUDGET_SECONDS_MIN,
  RETRIEVAL_MODES,
  TOP_K_MAX,
  TOP_K_MIN,
  type KbOption,
  type PolicyForm,
  type ResearchParamField,
} from '../types/key'
import {
  applyParamPreset,
  decomposeParamsValid,
  fundLlmQuota,
  llmCapabilitiesOpen,
  llmQuotaUnfunded,
  minResearchModelCalls,
  researchParamsValid,
} from '../utils/keyPolicy'

const form = defineModel<PolicyForm>({ required: true })

const props = defineProps<{
  kbOptions: KbOption[]
  plan: ConsolePlanSnapshot | null
}>()

const CAPABILITY_LABELS: Record<(typeof POLICY_CAPABILITY_FIELDS)[number], string> = {
  retrieve_allowed: 'retrieve · 检索',
  rewrite_allowed: 'rewrite · 查询改写',
  decompose_allowed: 'decompose · 查询分解',
  research_allowed: 'research · 研究模式',
  rerank_allowed: 'rerank · 结果重排',
}

function capabilityDisabled(field: (typeof POLICY_CAPABILITY_FIELDS)[number]): boolean {
  return props.plan !== null && !props.plan[field]
}

const rerankDisabled = computed<boolean>(
  () => props.plan !== null && !props.plan.rerank_allowed,
)

const llmUnfunded = computed<boolean>(() => llmQuotaUnfunded(form.value))

function onCapabilityChange(): void {
  if (!llmQuotaUnfunded(form.value) || !llmCapabilitiesOpen(form.value)) return
  const funded = fundLlmQuota(form.value, props.plan)
  if (funded === form.value) return
  form.value = funded
  if (funded.llm_qps > 0 || funded.llm_daily > 0) {
    ElMessage.info('已按套餐上限填入模型额度，可在「高级设置」里调小')
  }
}

const topKLabel = computed<string>(() => {
  const cap = props.plan?.max_top_k ?? 0
  return cap > 0 ? `返回条数（最高 ${cap}）` : '返回条数'
})

function quotaCeiling(key: (typeof QUOTA_INPUTS)[number]['key']): number {
  const plan = props.plan
  if (plan === null) return 1_000_000
  return plan[key]
}

const topKMax = computed(() => {
  const cap = props.plan?.max_top_k ?? 0
  return cap > 0 ? Math.min(TOP_K_MAX, cap) : TOP_K_MAX
})

const decomposeInvalid = computed<boolean>(() => !decomposeParamsValid(form.value))

const decomposePlanCap = computed<number | null>(() => {
  const cap = props.plan?.max_top_k ?? 0
  return cap > 0 && cap < form.value.decompose_per_sub_top_k ? cap : null
})

const decomposeHint = computed<string>(() => {
  const maxSub = form.value.decompose_max_sub_queries
  const perSub = form.value.decompose_per_sub_top_k
  const planCap = decomposePlanCap.value
  const effectivePerSub = planCap ?? perSub
  const maxTotal = maxSub * effectivePerSub
  const base = `单次分解最多拆出 ${maxSub} 条子问题，每条最多返回 ${effectivePerSub} 条切片，合并去重后最多返回 ${maxTotal} 条（直查仍走上方返回条数 ${form.value.retrieval_top_k}）`
  if (planCap !== null) {
    return `${base}；当前套餐单路封顶 ${planCap} 条，运行时会自动裁剪。`
  }
  return `${base}。`
})

const RESEARCH_INPUTS: readonly {
  key: ResearchParamField
  testId: string
  label: string
  min: number
  max: number
  defaultValue: number
  step: number
  unit: string
}[] = [
  {
    key: 'research_max_points',
    testId: 'research-max-points-input',
    label: '最大要点数',
    min: RESEARCH_MAX_POINTS_MIN,
    max: RESEARCH_MAX_POINTS_MAX,
    defaultValue: RESEARCH_MAX_POINTS_DEFAULT,
    step: 1,
    unit: '个',
  },
  {
    key: 'research_max_first_round_queries',
    testId: 'research-max-first-round-queries-input',
    label: '首轮并行查询数',
    min: RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN,
    max: RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX,
    defaultValue: RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
    step: 1,
    unit: '条',
  },
  {
    key: 'research_max_followup_rounds',
    testId: 'research-max-followup-rounds-input',
    label: '最大补证轮数',
    min: RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN,
    max: RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX,
    defaultValue: RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
    step: 1,
    unit: '轮',
  },
  {
    key: 'research_max_followup_queries',
    testId: 'research-max-followup-queries-input',
    label: '每轮补证查询数',
    min: RESEARCH_MAX_FOLLOWUP_QUERIES_MIN,
    max: RESEARCH_MAX_FOLLOWUP_QUERIES_MAX,
    defaultValue: RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
    step: 1,
    unit: '条',
  },
  {
    key: 'research_max_model_calls',
    testId: 'research-max-model-calls-input',
    label: '最大模型调用数',
    min: RESEARCH_MAX_MODEL_CALLS_MIN,
    max: RESEARCH_MAX_MODEL_CALLS_MAX,
    defaultValue: RESEARCH_MAX_MODEL_CALLS_DEFAULT,
    step: 1,
    unit: '次',
  },
  {
    key: 'research_stage_budget_seconds',
    testId: 'research-stage-budget-seconds-input',
    label: '阶段预算秒数',
    min: RESEARCH_STAGE_BUDGET_SECONDS_MIN,
    max: RESEARCH_STAGE_BUDGET_SECONDS_MAX,
    defaultValue: RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
    step: 5,
    unit: '秒',
  },
]

const researchInvalid = computed<boolean>(() => !researchParamsValid(form.value))

const researchMinModelCalls = computed<number>(() =>
  minResearchModelCalls(form.value.research_max_followup_rounds || 0),
)

const researchHint = computed<string>(() => {
  const first = form.value.research_max_first_round_queries
  const rounds = form.value.research_max_followup_rounds
  const perFollowup = form.value.research_max_followup_queries
  const totalSearches = first + rounds * perFollowup
  return `单次受控 Research 最多拆出 ${form.value.research_max_points} 个要点、执行 ${totalSearches} 次子检索（首轮 ${first} + ${rounds} 轮 × ${perFollowup}）、最多 ${form.value.research_max_model_calls} 次模型调用、阶段时间预算 ${form.value.research_stage_budget_seconds} 秒。`
})

function fillPresetByName(name: string): void {
  const preset = PARAM_PRESETS.find((item) => item.name === name)
  if (preset === undefined) return
  form.value = applyParamPreset(form.value, preset)
}

const advancedSummary = computed(
  () => `${form.value.retrieve_qps} 次/秒 · ${form.value.retrieve_daily} 次/天`,
)

const QUOTA_INPUTS: readonly {
  key: 'retrieve_qps' | 'retrieve_daily' | 'rerank_qps' | 'rerank_daily' | 'llm_qps' | 'llm_daily'
  label: string
  unit: string
  min: number
  step: number
}[] = [
  { key: 'retrieve_qps', label: '检索每秒上限', unit: '次/秒', min: 1, step: 1 },
  { key: 'retrieve_daily', label: '检索每日上限', unit: '次/天', min: 1, step: 100 },
  { key: 'rerank_qps', label: '重排每秒上限', unit: '次/秒', min: 0, step: 1 },
  { key: 'rerank_daily', label: '重排每日上限', unit: '次/天', min: 0, step: 100 },
  { key: 'llm_qps', label: '模型每秒上限', unit: '次/秒', min: 0, step: 1 },
  { key: 'llm_daily', label: '模型每日上限', unit: '次/天', min: 0, step: 100 },
]

const QUOTA_RULES_HINT =
  '此处限额按单把密钥独立计量（共用同一策略的每把 Key 各自享有该上限，总消耗仍受租户套餐封顶）。重排与模型填 0 表示不启用；重排额度用尽时自动跳过重排并标注，模型额度为 0 时改写 / 分解 / Research 将直接失败。'

const onlyKbId = computed(() => (props.kbOptions.length === 1 ? props.kbOptions[0].kb_id : null))
</script>

<template>
  <el-form label-position="top" class="space-y-6">
    <!-- ① 检索参数 -->
    <section class="panel p-4">
      <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3 class="section-title">检索参数</h3>
        <el-dropdown trigger="click" @command="fillPresetByName">
          <el-button size="small">使用预设配置</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item
                v-for="preset in PARAM_PRESETS"
                :key="preset.name"
                :command="preset.name"
              >
                <span class="font-medium text-ink">{{ preset.name }}</span>
                <span class="ml-2 text-xs text-muted">{{ preset.hint }}</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>

      <div class="grid gap-3 sm:grid-cols-3">
        <div>
          <label for="kp-retrieval-mode" class="field-label mb-1.5 block">检索方式</label>
          <el-select id="kp-retrieval-mode" v-model="form.retrieval_mode" class="w-full">
            <el-option v-for="mode in RETRIEVAL_MODES" :key="mode" :label="mode" :value="mode" />
          </el-select>
        </div>
        <div>
          <label for="kp-top-k" class="field-label mb-1.5 block">{{ topKLabel }}</label>
          <el-input-number
            id="kp-top-k"
            v-model="form.retrieval_top_k"
            :min="TOP_K_MIN"
            :max="topKMax"
            controls-position="right"
            class="!w-full"
          />
        </div>
        <div>
          <label for="kp-rerank" class="field-label mb-1.5 block">结果重排</label>
          <div class="flex h-8 items-center gap-2">
            <el-tooltip
              content="本套餐不支持"
              placement="top"
              :disabled="!rerankDisabled"
              :show-after="200"
            >
              <span class="inline-flex items-center gap-2">
                <el-switch
                  id="kp-rerank"
                  v-model="form.retrieval_rerank"
                  :disabled="rerankDisabled"
                />
                <span class="text-xs text-muted">
                  {{ form.retrieval_rerank ? '已开启' : '未开启' }}
                </span>
              </span>
            </el-tooltip>
          </div>
        </div>
      </div>
    </section>

    <!-- ② 数据范围 -->
    <section class="panel p-4">
      <div class="mb-2.5 flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-1.5">
          <h3 class="section-title">数据范围</h3>
          <InfoHint text="设置此策略允许检索的知识库白名单；未圈定任何库时无法检索。" />
        </div>
        <el-button
          v-if="onlyKbId !== null"
          link
          type="primary"
          size="small"
          class="!px-0"
          @click="form.allowed_kb_ids = [onlyKbId]"
        >
          圈定唯一那个库
        </el-button>
      </div>
      <el-select
        v-model="form.allowed_kb_ids"
        multiple
        filterable
        collapse-tags
        collapse-tags-tooltip
        class="w-full"
        placeholder="选择允许检索的知识库"
      >
        <el-option
          v-for="kb in kbOptions"
          :key="kb.kb_id"
          :label="kb.name"
          :value="kb.kb_id"
        />
      </el-select>
    </section>

    <!-- ③ 能力开关 -->
    <section class="panel p-4">
      <h3 class="section-title mb-2.5">能力开关</h3>
      <div class="grid gap-x-4 gap-y-2 sm:grid-cols-2">
        <el-tooltip
          v-for="field in POLICY_CAPABILITY_FIELDS"
          :key="field"
          content="本套餐不支持"
          placement="top"
          :disabled="!capabilityDisabled(field)"
          :show-after="200"
        >
          <span class="inline-flex">
            <el-checkbox
              v-model="form[field]"
              :disabled="capabilityDisabled(field)"
              @change="onCapabilityChange"
            >
              {{ CAPABILITY_LABELS[field] }}
            </el-checkbox>
          </span>
        </el-tooltip>
      </div>

      <p v-if="llmUnfunded" role="alert" class="callout callout--warn mt-3 text-xs">
        打开了「查询改写 / 分解 / 研究」之一，但「模型额度」两格还是 0：这本账没开，
        每次调用都会被拒（不是「调用太快」）。在「高级设置」里把模型每秒 / 每日上限填上，
        或者把这两个能力位关掉。
      </p>

      <Transition name="panel-reveal">
        <div
          v-if="form.decompose_allowed"
          data-testid="decompose-params-section"
          class="mt-3 rounded-control border border-line bg-surface p-3.5"
        >
          <div class="mb-2.5 flex items-center gap-1.5">
            <h4 class="text-[12.5px] font-semibold text-ink">查询分解参数</h4>
            <InfoHint
              data-testid="decompose-params-hint"
              :text="decomposeHint"
              label="查询分解参数说明"
              :max-width="320"
            />
          </div>
          <div class="grid gap-3 sm:grid-cols-2">
            <div>
              <label for="kp-decompose-max-sub" class="field-label mb-1 block">
                最多分解子问题数
              </label>
              <el-input-number
                id="kp-decompose-max-sub"
                v-model="form.decompose_max_sub_queries"
                data-testid="decompose-max-sub-queries-input"
                :min="DECOMPOSE_MAX_SUB_QUERIES_MIN"
                :max="DECOMPOSE_MAX_SUB_QUERIES_MAX"
                :step="1"
                step-strictly
                controls-position="right"
                class="!w-full"
              />
            </div>
            <div>
              <label for="kp-decompose-per-sub" class="field-label mb-1 block">
                每子问题返回条数
              </label>
              <el-input-number
                id="kp-decompose-per-sub"
                v-model="form.decompose_per_sub_top_k"
                data-testid="decompose-per-sub-top-k-input"
                :min="DECOMPOSE_PER_SUB_TOP_K_MIN"
                :max="DECOMPOSE_PER_SUB_TOP_K_MAX"
                :step="1"
                step-strictly
                controls-position="right"
                class="!w-full"
              />
            </div>
          </div>
          <p
            v-if="decomposeInvalid"
            data-testid="decompose-params-error"
            role="alert"
            class="callout callout--fail mt-2.5 text-xs"
          >
            最多分解子问题数需为 {{ DECOMPOSE_MAX_SUB_QUERIES_MIN }}–{{
              DECOMPOSE_MAX_SUB_QUERIES_MAX
            }}
            的整数，每子问题返回条数需为 {{ DECOMPOSE_PER_SUB_TOP_K_MIN }}–{{
              DECOMPOSE_PER_SUB_TOP_K_MAX
            }}
            的整数。
          </p>
        </div>
      </Transition>

      <Transition name="panel-reveal">
        <div
          v-if="form.research_allowed"
          data-testid="research-params-section"
          class="mt-3 rounded-control border border-line bg-surface p-3.5"
        >
          <div class="mb-2.5 flex items-center gap-1.5">
            <h4 class="text-[12.5px] font-semibold text-ink">受控 Research 预算参数</h4>
            <InfoHint
              data-testid="research-params-hint"
              :text="researchHint"
              label="受控 Research 预算说明"
              :max-width="340"
            />
          </div>
          <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <div v-for="input in RESEARCH_INPUTS" :key="input.key">
              <label :for="`kp-${input.key}`" class="field-label mb-1 block">
                {{ input.label }}
              </label>
              <el-input-number
                :id="`kp-${input.key}`"
                v-model="form[input.key]"
                :data-testid="input.testId"
                :min="input.min"
                :max="input.max"
                :step="input.step"
                step-strictly
                controls-position="right"
                class="!w-full"
              />
            </div>
          </div>
          <p
            v-if="researchInvalid"
            data-testid="research-params-error"
            role="alert"
            class="callout callout--fail mt-2.5 text-xs"
          >
            六项预算参数须为合法区间内的整数，且最大模型调用数不得低于当前补证轮数所需的最低次数（≥
            {{ researchMinModelCalls }} 次）。
          </p>
        </div>
      </Transition>
    </section>

    <!-- ④ 高级设置：三本账额度 / 结果形状 -->
    <section class="panel px-4 py-1">
      <el-collapse>
        <el-collapse-item name="advanced">
          <template #title>
            <span class="flex flex-wrap items-baseline gap-2">
              <span class="section-title">高级设置</span>
              <span class="text-xs tabular-nums text-muted">{{ advancedSummary }}</span>
            </span>
          </template>

          <div class="space-y-5 pt-1">
            <div>
              <div class="mb-2.5 flex items-center gap-1.5">
                <h4 class="text-[12.5px] font-semibold text-ink">限额（三本账）</h4>
                <InfoHint
                  data-testid="per-key-quota-note"
                  :text="QUOTA_RULES_HINT"
                  label="三本账限额说明"
                  :max-width="340"
                />
              </div>
              <div class="grid gap-3 sm:grid-cols-2">
                <div v-for="input in QUOTA_INPUTS" :key="input.key">
                  <label :for="`kp-${input.key}`" class="field-label mb-1 flex items-baseline justify-between">
                    <span>{{ input.label }}</span>
                    <span class="text-[11px] font-normal text-faint tabular-nums">
                      ≤ {{ quotaCeiling(input.key) }}
                    </span>
                  </label>
                  <el-input-number
                    :id="`kp-${input.key}`"
                    v-model="form[input.key]"
                    :min="input.min"
                    :max="quotaCeiling(input.key)"
                    :step="input.step"
                    controls-position="right"
                    class="!w-full"
                  />
                </div>
              </div>
            </div>

            <div class="border-t border-line pt-4">
              <h4 class="mb-2 text-[12.5px] font-semibold text-ink">结果形状</h4>
              <div class="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
                <el-checkbox v-model="form.include_parent">
                  small-to-big · 检索小块返回大块
                </el-checkbox>
                <el-checkbox v-model="form.expand_table_rows">
                  rows-to-table · 检索表行返回整表
                </el-checkbox>
              </div>
              <div class="mt-3 max-w-xs">
                <div class="mb-1 flex items-center gap-1.5">
                  <label for="kp-max-unit-chars" class="field-label">单条结果正文上限</label>
                  <InfoHint
                    :text="`范围 ${MAX_UNIT_CHARS_MIN}–${MAX_UNIT_CHARS_MAX} 字符，默认 ${MAX_UNIT_CHARS_DEFAULT}`"
                    label="正文上限说明"
                  />
                </div>
                <el-input-number
                  id="kp-max-unit-chars"
                  v-model="form.max_unit_chars"
                  :min="MAX_UNIT_CHARS_MIN"
                  :max="MAX_UNIT_CHARS_MAX"
                  :step="500"
                  controls-position="right"
                  class="!w-full"
                />
              </div>
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>
    </section>
  </el-form>
</template>
