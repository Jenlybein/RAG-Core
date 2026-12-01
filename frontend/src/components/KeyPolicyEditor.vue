<script setup lang="ts">
/**
 * 密钥配置编辑器：五组字段（范围 / 五个授权位 / 三本账额度 / 三项直参数 / 形状）。
 *
 * **职责边界**：它只「渲染表单并改父级传进来的那个 form 对象」，不发请求、不做自洽校验。
 * 校验与保存由 `KeysPage.vue` 调 `keyService` 完成，判定（哪些字段算改动、预设怎么填）
 * 由 `utils/keyPolicy.ts` 的纯函数给出——组件里再写一份就会出现「界面允许保存、
 * 后端 20015 拒绝」的分叉。
 *
 * **第 13 步起没有档位**（ADR-0032）：用多好由三项直参数表达，speed / balanced /
 * quality 只是「一键填好这三项」的预设按钮，不承诺链路、不参与判定。
 *
 * 排布按真实决策顺序：① 检索参数（主决策，预设按钮 + 三个可直接改的输入）→
 * ② 数据范围（Key 能查什么）→ ③ 能力开关（必须可见：参数想要重排，还得授权位允许）→
 * ④ 限额与结果形状收进「高级设置」折叠（默认收起，标题带实时摘要）。
 */
import { ElMessage } from 'element-plus'
import { computed } from 'vue'

import type { ConsolePlanSnapshot } from '../types/console'
import {
  DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
  DECOMPOSE_MAX_SUB_QUERIES_MAX,
  DECOMPOSE_MAX_SUB_QUERIES_MIN,
  DECOMPOSE_PER_SUB_TOP_K_DEFAULT,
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

/** 父级持有的表单对象：子组件直接改它，保存时读的是同一份状态。 */
const form = defineModel<PolicyForm>({ required: true })

const props = defineProps<{
  /** 控制面树里的库：`allowed_kb_ids` 的候选来源。 */
  kbOptions: KbOption[]
  /** `GET /console/me` 里的套餐快照：授权位与额度的上限；还没读到时为 `null`。 */
  plan: ConsolePlanSnapshot | null
}>()

/** 五个授权位的界面说法；字段名与套餐快照同名，置灰判定直接读 `plan[field]`。 */
const CAPABILITY_LABELS: Record<(typeof POLICY_CAPABILITY_FIELDS)[number], string> = {
  retrieve_allowed: 'retrieve · 检索',
  rewrite_allowed: 'rewrite · 查询改写',
  decompose_allowed: 'decompose · 查询分解',
  research_allowed: 'research · 研究模式',
  rerank_allowed: 'rerank · 结果重排',
}

/** 套餐没给的授权位要置灰：界面放行而保存被 20015 拒，是最糟的分叉。 */
function capabilityDisabled(field: (typeof POLICY_CAPABILITY_FIELDS)[number]): boolean {
  return props.plan !== null && !props.plan[field]
}

/** 套餐没给 rerank 位时，「结果重排」这个开关直接不可开——不是「开了也不生效」。 */
const rerankDisabled = computed<boolean>(
  () => props.plan !== null && !props.plan.rerank_allowed,
)

/**
 * 「打开了用大模型的能力，模型额度却还是 0」—— 这是一份**注定失败**的配置。
 *
 * 现场是：勾上「查询改写」、高级设置里的模型额度留着默认 0，一用「改写后检索」就收到
 * 「操作太频繁，稍等一会儿再试」。那句话会让人一直等下去——真正的原因是这本账没开，
 * 而它藏在折叠起来的「高级设置」里。所以这里在勾选的同一屏就把话说清。
 */
const llmUnfunded = computed<boolean>(() => llmQuotaUnfunded(form.value))

/**
 * 勾上一个用大模型的能力位时，把模型额度的 0 按套餐上限补上。
 *
 * 时机很关键：勾选那一刻就是用户表达「我要用它」的时刻。此时补齐是**看得见**的改动
 * （那两个输入框就在「高级设置」里，值会变），而不是运行时替他降级或替他拒绝。
 * 套餐本身给的是 0 时不补（没有上限可补），此时靠上面那条警告 + 后端的 20013 说真话。
 */
function onCapabilityChange(): void {
  if (!llmQuotaUnfunded(form.value) || !llmCapabilitiesOpen(form.value)) return
  const funded = fundLlmQuota(form.value, props.plan)
  if (funded === form.value) return
  form.value = funded
  if (funded.llm_qps > 0 || funded.llm_daily > 0) {
    ElMessage.info('已按套餐上限填入模型额度，可在「高级设置」里调小')
  }
}

/** 条数上限写进标签里，省掉字段下面那行「套餐封顶 N」：一句话说完，不留第二处解释。 */
const topKLabel = computed<string>(() => {
  const cap = props.plan?.max_top_k ?? 0
  return cap > 0 ? `返回条数（现套餐最高 ${cap} 条）` : '返回条数'
})

/**
 * 三本账每一项的套餐上限：**输入时**就封住，而不是等保存后回一个 20015。
 *
 * 后端仍会校验（它是最后一道，不是唯一一道）——这里做的是「不让错误产生」：填到
 * 100000 而套餐只给 25000 时，输入框本来就上不去，用户不必先读一段报错再回来改。
 * `plan` 还没拿到时不封顶，编辑框照旧可用，后端兜底。
 */
function quotaCeiling(key: (typeof QUOTA_INPUTS)[number]['key']): number {
  const plan = props.plan
  if (plan === null) return 1_000_000
  return plan[key]
}

/** 套餐的 `max_top_k` 封顶；0 表示不额外封顶，退回平台硬上限（与后端裁剪同义）。 */
const topKMax = computed(() => {
  const cap = props.plan?.max_top_k ?? 0
  return cap > 0 ? Math.min(TOP_K_MAX, cap) : TOP_K_MAX
})

/** 查询分解两项参数的合法性判定（与后端 2..6 / 1..5 严格整型边界对齐）。 */
const decomposeInvalid = computed<boolean>(() => !decomposeParamsValid(form.value))

/** 运行时每子问题实际生效上限：若套餐 max_top_k 更小，运行时会自动裁剪到套餐上限。 */
const decomposePlanCap = computed<number | null>(() => {
  const cap = props.plan?.max_top_k ?? 0
  return cap > 0 && cap < form.value.decompose_per_sub_top_k ? cap : null
})

/** 实时条数提示：清晰展示「最多子问题数 × 每子问题块数」的合并去重自然上限。 */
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

/** 受控 Research 六项预算参数输入框配置（与后端全局硬上下界同源，#267）。 */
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

/**
 * 预设是**动作**，不是**状态**：它们不出现在表单里（后端也没有这一列），只在用户
 * 主动选一下时把三项参数填好。所以界面用「按钮 + 下拉」而不是一排常驻的选中态按钮——
 * 常驻按钮会被读成「当前选的是 balanced 档」，而档位这个概念第 13 步已经不存在了。
 */
function fillPresetByName(name: string): void {
  const preset = PARAM_PRESETS.find((item) => item.name === name)
  if (preset === undefined) return
  form.value = applyParamPreset(form.value, preset)
}

/** 折叠面板的标题摘要：收起时也要能看出「现在是多少」，否则等于藏了信息。 */
const advancedSummary = computed(
  () => `${form.value.retrieve_qps} 次/秒 · ${form.value.retrieve_daily} 次/天`,
)

/** 六个额度输入框的配置：标签、单位、最小值、对应的套餐上限字段。 */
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

/** 只有一个库时不必让用户展开下拉：省掉一次没有信息量的点击。 */
const onlyKbId = computed(() => (props.kbOptions.length === 1 ? props.kbOptions[0].kb_id : null))
</script>

<template>
  <el-form label-position="top" class="space-y-6">
    <!-- ① 检索参数：主决策。预设按钮一键填三项，每一项仍可单独改 -->
    <section>
      <h3 class="section-title mb-2">检索参数</h3>
      <div class="mb-3">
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
          <label class="mb-1 block text-xs text-muted">检索方式</label>
          <el-select v-model="form.retrieval_mode" class="w-full">
            <el-option v-for="mode in RETRIEVAL_MODES" :key="mode" :label="mode" :value="mode" />
          </el-select>
        </div>
        <div>
          <label class="mb-1 block text-xs text-muted">{{ topKLabel }}</label>
          <el-input-number
            v-model="form.retrieval_top_k"
            :min="TOP_K_MIN"
            :max="topKMax"
            controls-position="right"
            class="!w-full"
          />
        </div>
        <div>
          <label class="mb-1 block text-xs text-muted">结果重排</label>
          <el-tooltip
            content="本套餐不支持"
            placement="top"
            :disabled="!rerankDisabled"
            :show-after="200"
          >
            <span class="inline-flex">
              <el-switch v-model="form.retrieval_rerank" :disabled="rerankDisabled" />
            </span>
          </el-tooltip>
        </div>
      </div>
    </section>

    <!-- ② 数据范围：第二重要的决定 -->
    <section>
      <h3 class="section-title mb-0.5">数据范围</h3>
      <p class="mb-2 text-xs text-muted">设置可以检索的知识库</p>
      <el-select
        v-model="form.allowed_kb_ids"
        multiple
        filterable
        collapse-tags
        collapse-tags-tooltip
        class="w-full"
        placeholder="未圈定任何库（不是全部）"
      >
        <el-option
          v-for="kb in kbOptions"
          :key="kb.kb_id"
          :label="kb.name"
          :value="kb.kb_id"
        />
      </el-select>
      <el-button
        v-if="onlyKbId !== null"
        link
        type="primary"
        size="small"
        class="!mt-1 !px-0"
        @click="form.allowed_kb_ids = [onlyKbId]"
      >
        圈定唯一那个库
      </el-button>
    </section>

    <!-- ③ 能力开关：五个授权位，套餐没给的置灰 -->
    <section>
      <h3 class="section-title mb-2">能力开关</h3>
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
      <!--
        能力位开着、模型额度为 0 = 每次调用都会被拒。这句话必须出现在**勾选的那一屏**：
        额度输入框在下面的折叠面板里，用户不展开就看不到自己漏了什么。
      -->
      <p v-if="llmUnfunded" class="mt-2 rounded bg-amber-50 px-2 py-1 text-xs text-amber-700">
        打开了「查询改写 / 分解 / 研究」之一，但「模型额度」两格还是 0：这本账没开，
        每次调用都会被拒（不是「调用太快」）。在「高级设置」里把模型每秒 / 每日上限填上，
        或者把这两个能力位关掉。
      </p>

      <!--
        查询分解独立参数（#244）：仅在勾选 decompose_allowed 时展开，未勾选时保持界面简洁无噪音。
        前端输入框边界与后端 20015 校验（2~6 / 1~5）保持一致，并实时计算合并上限提示。
      -->
      <div
        v-if="form.decompose_allowed"
        data-testid="decompose-params-section"
        class="mt-3 rounded-control border border-line bg-slate-50/70 p-3"
      >
        <h4 class="mb-2 text-[12px] font-semibold text-slate-700">查询分解参数</h4>
        <div class="grid gap-3 sm:grid-cols-2">
          <div>
            <label class="mb-1 block text-xs text-muted">
              最多分解子问题数（{{ DECOMPOSE_MAX_SUB_QUERIES_MIN }}–{{
                DECOMPOSE_MAX_SUB_QUERIES_MAX
              }}，默认 {{ DECOMPOSE_MAX_SUB_QUERIES_DEFAULT }}）
            </label>
            <el-input-number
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
            <label class="mb-1 block text-xs text-muted">
              每子问题返回条数（{{ DECOMPOSE_PER_SUB_TOP_K_MIN }}–{{
                DECOMPOSE_PER_SUB_TOP_K_MAX
              }}，默认 {{ DECOMPOSE_PER_SUB_TOP_K_DEFAULT }}）
            </label>
            <el-input-number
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
          class="mt-2 rounded bg-red-50 px-2 py-1 text-xs text-red-700"
        >
          最多分解子问题数需为 {{ DECOMPOSE_MAX_SUB_QUERIES_MIN }}–{{
            DECOMPOSE_MAX_SUB_QUERIES_MAX
          }}
          的整数，每子问题返回条数需为 {{ DECOMPOSE_PER_SUB_TOP_K_MIN }}–{{
            DECOMPOSE_PER_SUB_TOP_K_MAX
          }}
          的整数。
        </p>
        <p v-else class="mt-2 text-xs text-muted">{{ decomposeHint }}</p>
      </div>

      <!--
        受控 Research 独立预算参数（#267）：仅在勾选 research_allowed 时展开，未勾选时保持界面简洁。
        六项参数均受全局硬上下界约束，且最大模型调用数需满足 0 轮 ≥ 2 / R ≥ 1 轮 ≥ R + 3（与后端 20015 自洽校验对齐）。
      -->
      <div
        v-if="form.research_allowed"
        data-testid="research-params-section"
        class="mt-3 rounded-control border border-line bg-slate-50/70 p-3"
      >
        <h4 class="mb-2 text-[12px] font-semibold text-slate-700">受控 Research 预算参数</h4>
        <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div v-for="input in RESEARCH_INPUTS" :key="input.key">
            <label class="mb-1 block text-xs text-muted">
              {{ input.label }}（{{ input.min }}–{{ input.max }}{{ input.unit }}，默认
              {{ input.defaultValue }}）
            </label>
            <el-input-number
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
          class="mt-2 rounded bg-red-50 px-2 py-1 text-xs text-red-700"
        >
          六项预算参数须为合法区间内的整数，且最大模型调用数不得低于当前补证轮数所需的最低次数（≥
          {{ researchMinModelCalls }} 次）。
        </p>
        <p v-else class="mt-2 text-xs text-muted">{{ researchHint }}</p>
      </div>
    </section>

    <!-- ④ 高级：三本账额度 / 结果形状，默认收起 -->
    <el-collapse>
      <el-collapse-item name="advanced">
        <template #title>
          <span class="flex flex-wrap items-baseline gap-2">
            <span class="section-title">高级设置</span>
            <span class="text-xs text-muted">{{ advancedSummary }}</span>
          </span>
        </template>

        <div class="space-y-5 pt-1">
          <div>
            <h4 class="mb-1.5 text-[12px] font-semibold text-slate-700">限额（三本账）</h4>
            <p class="mb-2 text-xs text-muted">
              检索与重排的 0 表示「这本账不启用」；<strong>重排</strong>额度用尽时链路会跳过重排并
              如实标注，而<strong>模型</strong>额度跑到 0 会让改写 / 分解 / Research 直接失败。
            </p>
            <div class="grid gap-3 sm:grid-cols-2">
              <div v-for="input in QUOTA_INPUTS" :key="input.key">
                <label class="mb-1 block text-xs text-muted">
                  {{ input.label }}
                  <span class="text-slate-400">· 最高 {{ quotaCeiling(input.key) }}</span>
                </label>
                <div class="flex items-center gap-2">
                  <el-input-number
                    v-model="form[input.key]"
                    :min="input.min"
                    :max="quotaCeiling(input.key)"
                    :step="input.step"
                    controls-position="right"
                  />
                  <span class="text-xs text-muted">{{ input.unit }}</span>
                </div>
              </div>
            </div>
          </div>

          <div>
            <h4 class="mb-1.5 text-[12px] font-semibold text-slate-700">结果形状</h4>
            <!--
              这里显示的是**概念名**（small-to-big / rows-to-table），不是请求体字段名。
              字段仍然是 `include_parent` / `expand_table_rows`：后端那两个 schema 是
              `extra="forbid"`，把字段名一起改掉会立刻 20002。概念名是给人看的口径，
              字段名是契约，两者不必同名——但改契约要单独做一次迁移，不混在这次改文案里。
            -->
            <div class="grid gap-x-4 gap-y-1.5 sm:grid-cols-2">
              <el-checkbox v-model="form.include_parent">
                small-to-big · 检索小块返回大块
              </el-checkbox>
              <el-checkbox v-model="form.expand_table_rows">
                rows-to-table · 检索表行返回整表
              </el-checkbox>
            </div>
            <!--
              正文上限（第 16 步 #207）：与 `top_k` 同类——「这次调用要多少东西」。
              正常情况下它永不触发（节段 ≤ 库阈值 ≤ 上限），它管的是老索引、表格单元，
              以及「片边界使节段超阈值」的那一小撮。
            -->
            <div class="mt-2 flex items-center gap-2">
              <span class="text-xs text-slate-600">单条结果正文上限</span>
              <el-input-number
                v-model="form.max_unit_chars"
                :min="MAX_UNIT_CHARS_MIN"
                :max="MAX_UNIT_CHARS_MAX"
                :step="500"
                controls-position="right"
                class="w-32"
              />
              <span class="text-xs text-muted">
                {{ MAX_UNIT_CHARS_MIN }}–{{ MAX_UNIT_CHARS_MAX }} 字，默认
                {{ MAX_UNIT_CHARS_DEFAULT }}
              </span>
            </div>
          </div>
        </div>
      </el-collapse-item>
    </el-collapse>
  </el-form>
</template>