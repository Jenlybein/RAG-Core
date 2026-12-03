<script setup lang="ts">
/**
 * 账号注册页（`/admin/accounts/register`）：
 * 管理员在控制台内原子创建租户、默认最小权限密钥策略与初始登录账号，
 * 替代旧的 `scripts/create_tenant.py` CLI 流程。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import PageHeader from '../../components/PageHeader.vue'
import {
  ACCOUNTS_QUERY_KEY,
  PLANS_QUERY_KEY,
  createAccount,
  fetchPlans,
} from '../../services/consoleAdmin'
import type { CreateAccountData, CreateAccountRequest, PlanData } from '../../types/consoleAdmin'
import { errorText } from '../../utils/errorText'

const TENANT_ID_PATTERN = /^[a-z0-9][a-z0-9_-]*$/
const SLUG_ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789'
const UPPER_CHARS = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
const LOWER_CHARS = 'abcdefghijkmnopqrstuvwxyz'
const DIGIT_CHARS = '23456789'
const SYMBOL_CHARS = '!@#$%^&*-_=+'

function randomIndex(max: number): number {
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const buf = new Uint32Array(1)
    crypto.getRandomValues(buf)
    return buf[0] % max
  }
  return Math.floor(Math.random() * max)
}

function generateTenantId(): string {
  let suffix = ''
  for (let i = 0; i < 6; i += 1) {
    suffix += SLUG_ALPHABET[randomIndex(SLUG_ALPHABET.length)]
  }
  return `tenant_${suffix}`
}

function generateStrongPassword(length = 16): string {
  const required = [
    UPPER_CHARS[randomIndex(UPPER_CHARS.length)],
    LOWER_CHARS[randomIndex(LOWER_CHARS.length)],
    DIGIT_CHARS[randomIndex(DIGIT_CHARS.length)],
    SYMBOL_CHARS[randomIndex(SYMBOL_CHARS.length)],
  ]
  const all = UPPER_CHARS + LOWER_CHARS + DIGIT_CHARS + SYMBOL_CHARS
  const chars = [...required]
  while (chars.length < length) {
    chars.push(all[randomIndex(all.length)])
  }
  for (let i = chars.length - 1; i > 0; i -= 1) {
    const j = randomIndex(i + 1)
    const tmp = chars[i]
    chars[i] = chars[j]
    chars[j] = tmp
  }
  return chars.join('')
}

function formatNumber(value: number): string {
  return value.toLocaleString('zh-CN')
}

interface CreatedRecord {
  data: CreateAccountData
  password: string
}

const queryClient = useQueryClient()

const plansQuery = useQuery({
  queryKey: PLANS_QUERY_KEY,
  queryFn: fetchPlans,
})

const plans = computed<PlanData[]>(() => plansQuery.data.value?.plans ?? [])
const plansLoading = computed(() => plansQuery.isPending.value)
const plansError = computed(() =>
  plansQuery.isError.value ? errorText(plansQuery.error.value) : '',
)

const form = reactive<CreateAccountRequest>({
  tenant_id: '',
  tenant_name: '',
  plan_code: '',
  username: '',
  password: '',
})

const touched = reactive({
  tenant_id: false,
  tenant_name: false,
  plan_code: false,
  username: false,
  password: false,
})

const submitError = ref('')
const createdRecord = ref<CreatedRecord | null>(null)
const copied = ref(false)

watch(
  plans,
  (list) => {
    if (form.plan_code === '' && list.length > 0) {
      const preferred = list.find((item) => item.code === 'free') ?? list[0]
      form.plan_code = preferred.code
    }
  },
  { immediate: true },
)

const selectedPlan = computed<PlanData | null>(() => {
  if (form.plan_code === '') return null
  return plans.value.find((item) => item.code === form.plan_code) ?? null
})

const fieldErrors = computed(() => {
  const tid = form.tenant_id.trim()
  const tname = form.tenant_name.trim()
  const uname = form.username.trim()
  const pwd = form.password

  let tenant_id = ''
  if (tid.length === 0) {
    tenant_id = '请填写租户 ID'
  } else if (tid.length < 2 || tid.length > 64) {
    tenant_id = '租户 ID 长度须为 2–64 位'
  } else if (!TENANT_ID_PATTERN.test(tid)) {
    tenant_id = '须以小写字母或数字开头，仅允许小写字母、数字、连字符和下划线'
  }

  let tenant_name = ''
  if (tname.length === 0) {
    tenant_name = '请填写租户名称'
  } else if (tname.length > 128) {
    tenant_name = '租户名称不能超过 128 个字符'
  }

  const plan_code = form.plan_code.trim().length === 0 ? '请选择初始套餐' : ''

  let username = ''
  if (uname.length === 0) {
    username = '请填写登录用户名'
  } else if (uname.length < 2 || uname.length > 64) {
    username = '用户名长度须为 2–64 位'
  }

  let password = ''
  if (pwd.length === 0) {
    password = '请填写初始密码'
  } else if (pwd.length < 8) {
    password = '初始密码至少 8 位字符'
  } else if (pwd.length > 128) {
    password = '初始密码不能超过 128 位字符'
  }

  return { tenant_id, tenant_name, plan_code, username, password }
})

const hasValidationError = computed(() =>
  Object.values(fieldErrors.value).some((msg) => msg !== ''),
)

const registerMutation = useMutation({
  mutationFn: (payload: CreateAccountRequest) => createAccount(payload),
  onSuccess: async (data, variables) => {
    submitError.value = ''
    copied.value = false
    createdRecord.value = { data, password: variables.password }
    ElMessage.success('租户与初始账号已创建')
    await queryClient.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEY })
  },
  onError: (error) => {
    const msg = errorText(error)
    submitError.value = msg
    ElMessage.error(msg)
  },
})

const submitting = computed(() => registerMutation.isPending.value)

function onGenerateTenantId(): void {
  form.tenant_id = generateTenantId()
  touched.tenant_id = true
  submitError.value = ''
}

function onGeneratePassword(): void {
  form.password = generateStrongPassword()
  touched.password = true
  submitError.value = ''
}

function handleSubmit(): void {
  touched.tenant_id = true
  touched.tenant_name = true
  touched.plan_code = true
  touched.username = true
  touched.password = true
  submitError.value = ''

  if (hasValidationError.value) return

  registerMutation.mutate({
    tenant_id: form.tenant_id.trim(),
    tenant_name: form.tenant_name.trim(),
    plan_code: form.plan_code.trim(),
    username: form.username.trim(),
    password: form.password,
  })
}

function resetForNext(): void {
  createdRecord.value = null
  submitError.value = ''
  copied.value = false
  form.tenant_id = ''
  form.tenant_name = ''
  form.username = ''
  form.password = ''
  touched.tenant_id = false
  touched.tenant_name = false
  touched.username = false
  touched.password = false
}

function buildCredentialsText(record: CreatedRecord): string {
  return [
    `租户 ID: ${record.data.tenant_id}`,
    `租户名称: ${record.data.tenant_name}`,
    `初始套餐: ${record.data.plan_name} (${record.data.plan_code})`,
    `登录用户名: ${record.data.username}`,
    `初始密码: ${record.password}`,
    `默认密钥策略 ID: ${record.data.default_policy_id}`,
  ].join('\n')
}

async function copyAllCredentials(): Promise<void> {
  if (!createdRecord.value) return
  const text = buildCredentialsText(createdRecord.value)
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const textarea = document.createElement('textarea')
      textarea.value = text
      textarea.style.position = 'fixed'
      textarea.style.opacity = '0'
      document.body.appendChild(textarea)
      textarea.select()
      document.execCommand('copy')
      document.body.removeChild(textarea)
    }
    copied.value = true
    ElMessage.success('已复制全部凭据')
  } catch {
    ElMessage.error('复制失败，请手动选中复制')
  }
}

const capabilityList = computed(() => {
  const plan = selectedPlan.value
  if (!plan) return []
  return [
    { key: 'retrieve', label: '基础检索', allowed: plan.retrieve_allowed },
    { key: 'rewrite', label: '查询改写', allowed: plan.rewrite_allowed },
    { key: 'decompose', label: '查询分解', allowed: plan.decompose_allowed },
    { key: 'research', label: '深度研究', allowed: plan.research_allowed },
    { key: 'rerank', label: '重排 Rerank', allowed: plan.rerank_allowed },
  ]
})
</script>

<template>
  <section class="space-y-6">
    <PageHeader
      title="账号注册"
      subtitle="原子创建新租户、默认最小权限密钥策略与初始登录账号，并写入审计日志。"
      :breadcrumbs="[
        { label: '租户与账号', to: '/admin/accounts' },
        { label: '账号注册' },
      ]"
    >
      <template #actions>
        <RouterLink to="/admin/accounts">
          <el-button size="small">前往账号管理</el-button>
        </RouterLink>
      </template>
    </PageHeader>

    <div class="grid grid-cols-1 items-start gap-6 lg:grid-cols-12">
      <!-- 左栏：注册表单 或 创建成功一次性凭据卡片 -->
      <div class="lg:col-span-7">
        <!-- 创建成功卡片 -->
        <section
          v-if="createdRecord !== null"
          data-testid="register-success-card"
          class="card card-body space-y-5 border-ok/35"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="space-y-1">
              <div class="flex items-center gap-2">
                <span
                  class="inline-flex h-6 w-6 items-center justify-center rounded-full bg-ok/15 text-xs font-semibold text-ok"
                  aria-hidden="true"
                >
                  ✓
                </span>
                <h2 class="section-title">租户与初始账号已创建</h2>
              </div>
              <p class="section-hint">
                初始密码仅在当前页面展示一次，离开或继续注册后无法再次查看，请立即复制交付。
              </p>
            </div>
          </div>

          <dl class="divide-y divide-line/80 rounded-control border border-line bg-surface-muted/50 px-4">
            <div class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
              <dt class="text-muted">租户 ID</dt>
              <dd class="mono-tag">{{ createdRecord.data.tenant_id }}</dd>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
              <dt class="text-muted">租户名称</dt>
              <dd class="font-medium text-ink">{{ createdRecord.data.tenant_name }}</dd>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
              <dt class="text-muted">初始套餐</dt>
              <dd class="flex items-center gap-1.5 font-medium text-ink">
                <span>{{ createdRecord.data.plan_name }}</span>
                <span class="mono-tag">{{ createdRecord.data.plan_code }}</span>
              </dd>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
              <dt class="text-muted">登录用户名</dt>
              <dd class="mono-tag">{{ createdRecord.data.username }}</dd>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
              <dt class="text-muted">初始密码</dt>
              <dd class="mono-tag font-semibold text-accent">{{ createdRecord.password }}</dd>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
              <dt class="text-muted">默认密钥策略 ID</dt>
              <dd class="mono-tag">{{ createdRecord.data.default_policy_id }}</dd>
            </div>
          </dl>

          <div class="flex flex-wrap items-center gap-3 pt-1">
            <el-button type="primary" data-testid="copy-credentials-btn" @click="copyAllCredentials">
              {{ copied ? '已复制全部凭据' : '复制全部凭据' }}
            </el-button>
            <el-button data-testid="register-next-btn" @click="resetForNext">
              继续注册下一个
            </el-button>
            <RouterLink
              to="/admin/accounts"
              class="ml-auto text-sm font-medium text-accent transition-colors hover:underline"
            >
              前往账号管理 →
            </RouterLink>
          </div>
        </section>

        <!-- 注册表单 -->
        <section v-else class="card card-body space-y-5">
          <div>
            <h2 class="section-title">租户与账号信息</h2>
            <p class="section-hint">
              创建后会自动为该租户生成一套最小权限的默认密钥策略，立即可用初始账号登录控制台。
            </p>
          </div>

          <div v-if="plansError !== ''" class="callout callout--fail" role="alert">
            套餐列表读取失败：{{ plansError }}
          </div>

          <div v-if="submitError !== ''" class="callout callout--fail" role="alert">
            {{ submitError }}
          </div>

          <form class="space-y-4" novalidate @submit.prevent="handleSubmit">
            <!-- 租户 ID -->
            <div class="space-y-1.5">
              <div class="flex items-center justify-between gap-2">
                <label for="register-tenant-id" class="field-label">
                  租户 ID <span class="text-fail">*</span>
                </label>
                <el-button
                  size="small"
                  link
                  type="primary"
                  data-testid="generate-tenant-id-btn"
                  @click="onGenerateTenantId"
                >
                  随机生成
                </el-button>
              </div>
              <el-input
                id="register-tenant-id"
                v-model="form.tenant_id"
                placeholder="例如：tenant_acme"
                autocomplete="off"
                :disabled="submitting"
                @blur="touched.tenant_id = true"
              />
              <p v-if="touched.tenant_id && fieldErrors.tenant_id" class="text-xs text-fail">
                {{ fieldErrors.tenant_id }}
              </p>
              <p v-else class="hint">
                全局唯一标识，小写字母或数字开头，仅允许小写字母、数字、连字符和下划线。
              </p>
            </div>

            <!-- 租户名称 -->
            <div class="space-y-1.5">
              <label for="register-tenant-name" class="field-label">
                租户名称 <span class="text-fail">*</span>
              </label>
              <el-input
                id="register-tenant-name"
                v-model="form.tenant_name"
                placeholder="例如：星辰智能客服"
                autocomplete="off"
                :disabled="submitting"
                @blur="touched.tenant_name = true"
              />
              <p v-if="touched.tenant_name && fieldErrors.tenant_name" class="text-xs text-fail">
                {{ fieldErrors.tenant_name }}
              </p>
            </div>

            <!-- 初始套餐 -->
            <div class="space-y-1.5">
              <label for="register-plan-code" class="field-label">
                初始套餐 <span class="text-fail">*</span>
              </label>
              <el-select
                id="register-plan-code"
                v-model="form.plan_code"
                placeholder="选择初始套餐"
                class="w-full"
                :loading="plansLoading"
                :disabled="submitting || plans.length === 0"
                @blur="touched.plan_code = true"
              >
                <el-option
                  v-for="plan in plans"
                  :key="plan.code"
                  :value="plan.code"
                  :label="`${plan.name}（${plan.code}）`"
                />
              </el-select>
              <p v-if="touched.plan_code && fieldErrors.plan_code" class="text-xs text-fail">
                {{ fieldErrors.plan_code }}
              </p>
            </div>

            <div class="border-t border-line/70 pt-4">
              <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <!-- 登录用户名 -->
                <div class="space-y-1.5">
                  <label for="register-username" class="field-label">
                    登录用户名 <span class="text-fail">*</span>
                  </label>
                  <el-input
                    id="register-username"
                    v-model="form.username"
                    placeholder="例如：acme_admin"
                    autocomplete="off"
                    :disabled="submitting"
                    @blur="touched.username = true"
                  />
                  <p v-if="touched.username && fieldErrors.username" class="text-xs text-fail">
                    {{ fieldErrors.username }}
                  </p>
                </div>

                <!-- 初始密码 -->
                <div class="space-y-1.5">
                  <div class="flex items-center justify-between gap-2">
                    <label for="register-password" class="field-label">
                      初始密码 <span class="text-fail">*</span>
                    </label>
                    <el-button
                      size="small"
                      link
                      type="primary"
                      data-testid="generate-password-btn"
                      @click="onGeneratePassword"
                    >
                      生成强密码
                    </el-button>
                  </div>
                  <el-input
                    id="register-password"
                    v-model="form.password"
                    type="password"
                    show-password
                    placeholder="至少 8 位字符"
                    autocomplete="new-password"
                    :disabled="submitting"
                    @blur="touched.password = true"
                  />
                  <p v-if="touched.password && fieldErrors.password" class="text-xs text-fail">
                    {{ fieldErrors.password }}
                  </p>
                </div>
              </div>
            </div>

            <div class="flex items-center justify-end gap-3 pt-2">
              <el-button
                type="primary"
                native-type="submit"
                data-testid="submit-register-btn"
                :loading="submitting"
                :disabled="plansLoading || plans.length === 0"
              >
                创建租户与账号
              </el-button>
            </div>
          </form>
        </section>
      </div>

      <!-- 右栏：所选套餐配额速览卡 -->
      <aside class="lg:col-span-5">
        <section data-testid="plan-preview-card" class="card card-body space-y-5">
          <div class="flex items-center justify-between gap-2">
            <div>
              <h2 class="section-title">套餐配额速览</h2>
              <p class="section-hint">实时预览即将授予该租户的能力位、日额度与规模上限。</p>
            </div>
            <span v-if="selectedPlan" class="mono-tag shrink-0">{{ selectedPlan.code }}</span>
          </div>

          <!-- 加载中骨架 -->
          <div v-if="plansLoading" class="space-y-3">
            <div class="h-5 w-32 animate-pulse rounded bg-surface-sunken" />
            <div class="h-16 w-full animate-pulse rounded bg-surface-sunken" />
            <div class="h-24 w-full animate-pulse rounded bg-surface-sunken" />
          </div>

          <div v-else-if="selectedPlan === null" class="py-6 text-center text-sm text-muted">
            请先在左侧选择初始套餐。
          </div>

          <template v-else>
            <!-- 套餐标题条 -->
            <div class="rounded-control border border-line bg-surface-muted/60 px-3.5 py-2.5">
              <p class="text-sm font-semibold text-ink">{{ selectedPlan.name }}</p>
              <p class="mt-0.5 text-xs text-muted">
                套餐编码 <span class="font-mono text-ink">{{ selectedPlan.code }}</span>
              </p>
            </div>

            <!-- 五项能力授权位 -->
            <div class="space-y-2">
              <p class="field-label">能力授权位</p>
              <div class="flex flex-wrap gap-2">
                <span
                  v-for="cap in capabilityList"
                  :key="cap.key"
                  class="inline-flex items-center gap-1.5 rounded-pill border px-2.5 py-1 text-xs font-medium"
                  :class="
                    cap.allowed
                      ? 'border-ok/30 bg-ok/10 text-ok'
                      : 'border-line bg-surface-muted text-faint'
                  "
                >
                  <span aria-hidden="true">{{ cap.allowed ? '✓' : '×' }}</span>
                  <span>{{ cap.label }}</span>
                </span>
              </div>
            </div>

            <!-- 日额度与 QPS -->
            <div class="space-y-2">
              <p class="field-label">日额度与速率上限</p>
              <div class="grid grid-cols-2 gap-2.5">
                <div class="rounded-control border border-line bg-surface-muted/40 p-3">
                  <p class="text-[11px] text-muted">基础检索</p>
                  <p class="mt-1 text-sm font-semibold tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.retrieve_daily) }} 次/天
                  </p>
                  <p class="text-[11px] tabular-nums text-muted">
                    {{ formatNumber(selectedPlan.retrieve_qps) }} QPS
                  </p>
                </div>
                <div class="rounded-control border border-line bg-surface-muted/40 p-3">
                  <p class="text-[11px] text-muted">重排 Rerank</p>
                  <p class="mt-1 text-sm font-semibold tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.rerank_daily) }} 次/天
                  </p>
                  <p class="text-[11px] tabular-nums text-muted">
                    {{ formatNumber(selectedPlan.rerank_qps) }} QPS
                  </p>
                </div>
                <div class="rounded-control border border-line bg-surface-muted/40 p-3">
                  <p class="text-[11px] text-muted">大模型 LLM</p>
                  <p class="mt-1 text-sm font-semibold tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.llm_daily) }} 次/天
                  </p>
                  <p class="text-[11px] tabular-nums text-muted">
                    {{ formatNumber(selectedPlan.llm_qps) }} QPS
                  </p>
                </div>
                <div class="rounded-control border border-line bg-surface-muted/40 p-3">
                  <p class="text-[11px] text-muted">每日切块额度</p>
                  <p class="mt-1 text-sm font-semibold tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.chunk_daily_tokens) }}
                  </p>
                  <p class="text-[11px] text-muted">tokens / 天</p>
                </div>
              </div>
            </div>

            <!-- 静态规模上限 -->
            <div class="space-y-2">
              <p class="field-label">规模与质量上限</p>
              <dl class="divide-y divide-line/70 rounded-control border border-line px-3.5 text-xs">
                <div class="flex items-center justify-between py-2">
                  <dt class="text-muted">最大知识库数</dt>
                  <dd class="font-medium tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.max_kb) }} 个
                  </dd>
                </div>
                <div class="flex items-center justify-between py-2">
                  <dt class="text-muted">单次检索最大库数</dt>
                  <dd class="font-medium tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.max_kb_per_retrieve) }} 个
                  </dd>
                </div>
                <div class="flex items-center justify-between py-2">
                  <dt class="text-muted">单库最大文档数</dt>
                  <dd class="font-medium tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.max_documents_per_kb) }} 篇
                  </dd>
                </div>
                <div class="flex items-center justify-between py-2">
                  <dt class="text-muted">单库最大 Token</dt>
                  <dd class="font-medium tabular-nums text-ink">
                    {{ formatNumber(selectedPlan.max_tokens_per_kb) }} tokens
                  </dd>
                </div>
                <div class="flex items-center justify-between py-2">
                  <dt class="text-muted">单次检索最大 Top-K</dt>
                  <dd class="font-medium tabular-nums text-ink">
                    {{
                      selectedPlan.max_top_k === 0
                        ? '跟随平台上限'
                        : formatNumber(selectedPlan.max_top_k)
                    }}
                  </dd>
                </div>
              </dl>
            </div>
          </template>
        </section>
      </aside>
    </div>
  </section>
</template>
