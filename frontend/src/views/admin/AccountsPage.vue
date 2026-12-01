<script setup lang="ts">
/**
 * 账号管理页：管理员跨租户看账号，并对三件事做写操作 —— 停用/启用账号、
 * 停用/启用所属租户、换租户的套餐。
 *
 * 三条纪律写在页面里，因为它们是「页面什么时候请求」而不是服务层的事：
 *
 * 1. **每个写操作都先二次确认**：这三项都立刻影响线上判定，误点一次就是客户调不动；
 * 2. **成功后失效账号查询**：服务端改完即生效（判定每次现读账号/租户/套餐），页面只负责
 *    把缓存丢掉、下一次请求拿到新值，不做本地「乐观改一行」；
 * 3. **停用只改状态、不删会话行**（后端行为）：旧 cookie 在下一次请求就被状态判定拦下，
 *    所以文案写「下一次请求失效」，不写「立即退出登录」。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, ref } from 'vue'

import PageHeader from '../../components/PageHeader.vue'
import {
  ACCOUNTS_QUERY_KEY,
  PLANS_QUERY_KEY,
  fetchAccounts,
  fetchPlans,
  updateAccount,
} from '../../services/consoleAdmin'
import type { AccountItem, AccountPatchRequest } from '../../types/consoleAdmin'
import { errorText } from '../../utils/errorText'
import { statusLabel as sharedStatusLabel, statusPillStyle } from '../../utils/statusPill'

type AccountFilter = 'all' | 'user' | 'admin' | 'disabled'

const FILTER_OPTIONS: readonly { value: AccountFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'user', label: '租户账号' },
  { value: 'admin', label: '管理员' },
  { value: 'disabled', label: '已停用' },
]

const queryClient = useQueryClient()

const accountsQuery = useQuery({ queryKey: ACCOUNTS_QUERY_KEY, queryFn: fetchAccounts })
const plansQuery = useQuery({ queryKey: PLANS_QUERY_KEY, queryFn: fetchPlans })

const accounts = computed(() => accountsQuery.data.value?.accounts ?? [])
const plans = computed(() => plansQuery.data.value?.plans ?? [])
const loading = computed(() => accountsQuery.isPending.value)
const loadError = computed(() =>
  accountsQuery.isError.value ? errorText(accountsQuery.error.value) : '',
)
const plansError = computed(() =>
  plansQuery.isError.value ? errorText(plansQuery.error.value) : '',
)

const searchQuery = ref('')
const filterMode = ref<AccountFilter>('all')

const activeCount = computed(
  () => accounts.value.filter((item) => item.status === 'active').length,
)
const disabledCount = computed(
  () => accounts.value.filter((item) => item.status !== 'active').length,
)

const filteredAccounts = computed(() => {
  const kw = searchQuery.value.trim().toLowerCase()
  return accounts.value.filter((row) => {
    if (filterMode.value === 'user' && row.role !== 'user') return false
    if (filterMode.value === 'admin' && row.role !== 'admin') return false
    if (
      filterMode.value === 'disabled' &&
      row.status === 'active' &&
      (row.tenant_status === null || row.tenant_status === 'active')
    ) {
      return false
    }
    if (kw !== '') {
      const matchUser = row.username.toLowerCase().includes(kw)
      const matchTenantName = (row.tenant_name ?? '').toLowerCase().includes(kw)
      const matchTenantId = (row.tenant_id ?? '').toLowerCase().includes(kw)
      if (!matchUser && !matchTenantName && !matchTenantId) return false
    }
    return true
  })
})

const saveMutation = useMutation({
  mutationFn: (input: { accountId: string; patch: AccountPatchRequest }) =>
    updateAccount(input.accountId, input.patch),
  onSuccess: async () => {
    ElMessage.success('已保存：下一次请求即按新设置判定')
    await queryClient.invalidateQueries({ queryKey: ACCOUNTS_QUERY_KEY })
  },
  onError: (error) => {
    ElMessage.error(errorText(error))
  },
})

const saving = computed(() => saveMutation.isPending.value)

async function confirmThen(message: string, run: () => void): Promise<void> {
  try {
    await ElMessageBox.confirm(message, '确认操作', {
      type: 'warning',
      confirmButtonText: '确认',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  run()
}

function statusLabel(status: string | null): string {
  if (status === null || status === '') return '—'
  return sharedStatusLabel(status)
}

function hasStatus(status: string | null): boolean {
  return status !== null && status !== ''
}

function roleLabel(role: string): string {
  if (role === 'admin') return '管理员'
  if (role === 'user') return '租户账号'
  return role
}

function tenantLabel(row: AccountItem): string {
  if (row.tenant_id === null) return '不属于任何租户'
  return row.tenant_name ?? row.tenant_id
}

async function toggleAccount(row: AccountItem): Promise<void> {
  const target = row.status === 'active' ? 'disabled' : 'active'
  await confirmThen(
    target === 'disabled'
      ? `确认停用账号「${row.username}」？停用后它已登录的会话会在下一次请求失效。`
      : `确认启用账号「${row.username}」？`,
    () => saveMutation.mutate({ accountId: row.account_id, patch: { status: target } }),
  )
}

async function toggleTenant(row: AccountItem): Promise<void> {
  if (row.tenant_id === null) return
  const target = row.tenant_status === 'active' ? 'disabled' : 'active'
  await confirmThen(
    target === 'disabled'
      ? `确认停用租户「${tenantLabel(row)}」？这个租户下所有账号与 Key 的下一次调用都会被拦下。`
      : `确认启用租户「${tenantLabel(row)}」？`,
    () =>
      saveMutation.mutate({
        accountId: row.account_id,
        patch: { tenant_status: target },
      }),
  )
}

function onPlanChange(row: AccountItem, value: unknown): void {
  if (typeof value !== 'number') return
  if (row.plan?.plan_id === value) return
  const plan = plans.value.find((item) => item.plan_id === value)
  void confirmThen(
    `确认把租户「${tenantLabel(row)}」的套餐换成「${plan?.name ?? value}」？` +
      '套餐决定租户的额度上限，换完下一次请求即按新套餐判定。',
    () => saveMutation.mutate({ accountId: row.account_id, patch: { plan_id: value } }),
  )
}

async function refresh(): Promise<void> {
  await Promise.all([accountsQuery.refetch(), plansQuery.refetch()])
}
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="账号管理" subtitle="跨租户管理账号与租户启停状态，并调整所属租户的套餐。">
      <template #badge>
        <span
          v-if="accounts.length > 0"
          class="inline-flex items-center gap-1.5 whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2.5 py-0.5 text-xs tabular-nums text-muted"
        >
          <span class="text-ok">活跃 {{ activeCount }}</span>
          <span aria-hidden="true">·</span>
          <span :class="disabledCount > 0 ? 'text-fail' : 'text-muted'">
            停用 {{ disabledCount }}
          </span>
        </span>
      </template>
      <template #actions>
        <el-button
          size="small"
          :loading="accountsQuery.isFetching.value || plansQuery.isFetching.value"
          @click="refresh"
        >
          刷新
        </el-button>
      </template>
    </PageHeader>

    <section class="card card-body space-y-4">
      <div v-if="plansError !== ''" class="callout callout--fail" role="alert">
        套餐列表读取失败：{{ plansError }}
      </div>

      <!-- 搜索与分段筛选条 -->
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-3">
          <el-input
            v-model="searchQuery"
            size="small"
            clearable
            placeholder="搜索用户名 / 租户名称或 ID"
            class="!w-60"
          />
          <el-radio-group v-model="filterMode" size="small">
            <el-radio-button
              v-for="item in FILTER_OPTIONS"
              :key="item.value"
              :value="item.value"
            >
              {{ item.label }}
            </el-radio-button>
          </el-radio-group>
        </div>

        <span
          v-if="!loading && accounts.length > 0"
          class="whitespace-nowrap text-xs tabular-nums text-muted"
        >
          显示 {{ filteredAccounts.length }} / {{ accounts.length }} 个账号
        </span>
      </div>

      <!-- 加载骨架 -->
      <div v-if="loading" class="space-y-3 py-2">
        <div
          v-for="n in 4"
          :key="n"
          class="flex items-center justify-between gap-4 rounded-control border border-line bg-surface-muted/50 px-4 py-3.5"
        >
          <div class="h-4 w-40 animate-pulse rounded bg-surface-sunken" />
          <div class="h-4 w-36 animate-pulse rounded bg-surface-sunken" />
          <div class="h-7 w-40 animate-pulse rounded bg-surface-sunken" />
          <div class="h-4 w-28 animate-pulse rounded bg-surface-sunken" />
        </div>
      </div>

      <div v-else-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
        <p>账号列表读取失败：{{ loadError }}</p>
        <el-button size="small" @click="refresh">重试</el-button>
      </div>

      <div v-else class="overflow-x-auto">
        <div v-if="accounts.length === 0" class="py-10 text-center">
          <p class="text-[15px] font-semibold text-ink">还没有账号</p>
        </div>

        <div v-else-if="filteredAccounts.length === 0" class="py-10 text-center">
          <p class="text-sm font-medium text-ink">没有匹配的账号</p>
          <p class="mt-1 text-xs text-muted">试试清除关键词或切换到「全部」。</p>
        </div>

        <table v-else class="min-w-full text-sm">
          <thead>
            <tr>
              <th class="th-label px-3 py-2.5 text-left">账号</th>
              <th class="th-label px-3 py-2.5 text-left">所属租户</th>
              <th class="th-label px-3 py-2.5 text-left">套餐</th>
              <th class="th-label px-3 py-2.5 text-right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in filteredAccounts"
              :key="row.account_id"
              class="border-t border-line align-middle transition-colors duration-150 hover:bg-surface-muted/60"
            >
              <!-- 账号：用户名 + 角色胶囊 + 账号状态胶囊 -->
              <td class="px-3 py-3">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-medium text-ink">{{ row.username }}</span>
                  <span
                    class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                    :class="
                      row.role === 'admin'
                        ? 'border-accent/25 bg-accent-soft text-accent'
                        : 'border-line bg-surface-muted text-muted'
                    "
                  >
                    {{ roleLabel(row.role) }}
                  </span>
                  <span
                    v-if="hasStatus(row.status)"
                    class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill px-2 py-0.5 text-[11px] font-medium"
                    :style="statusPillStyle(row.status)"
                  >
                    {{ statusLabel(row.status) }}
                  </span>
                </div>
              </td>

              <!-- 所属租户：可下钻至租户用量 + 租户状态胶囊 -->
              <td class="px-3 py-3">
                <div v-if="row.tenant_id !== null" class="flex flex-wrap items-center gap-2">
                  <RouterLink
                    :to="`/admin/usage/${encodeURIComponent(row.tenant_id)}`"
                    class="font-medium text-ink transition-colors duration-150 hover:text-accent"
                    :title="`查看租户 ${row.tenant_id} 的用量详情`"
                  >
                    {{ tenantLabel(row) }}
                  </RouterLink>
                  <span
                    v-if="hasStatus(row.tenant_status)"
                    class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill px-2 py-0.5 text-[11px] font-medium"
                    :style="statusPillStyle(row.tenant_status)"
                  >
                    {{ statusLabel(row.tenant_status) }}
                  </span>
                </div>
                <span v-else class="text-xs text-faint">—</span>
              </td>

              <!-- 套餐：租户账号直接行内切换，管理员展示 — -->
              <td class="px-3 py-3">
                <el-select
                  v-if="row.tenant_id !== null"
                  :model-value="row.plan?.plan_id"
                  placeholder="选择套餐"
                  size="small"
                  class="!w-48"
                  :disabled="saving || plans.length === 0"
                  @change="(value) => onPlanChange(row, value)"
                >
                  <el-option
                    v-for="plan in plans"
                    :key="plan.plan_id"
                    :value="plan.plan_id"
                    :label="`${plan.name}（${plan.code}）`"
                  />
                </el-select>
                <span v-else class="text-xs text-faint">—</span>
              </td>

              <!-- 操作：单行克制危险色按钮 -->
              <td class="whitespace-nowrap px-3 py-3 text-right">
                <div class="inline-flex items-center justify-end gap-3">
                  <el-button
                    link
                    size="small"
                    :type="row.status === 'active' ? 'danger' : 'primary'"
                    :disabled="saving"
                    @click="toggleAccount(row)"
                  >
                    {{ row.status === 'active' ? '停用账号' : '启用账号' }}
                  </el-button>
                  <el-button
                    v-if="row.tenant_id !== null"
                    link
                    size="small"
                    :type="row.tenant_status === 'active' ? 'danger' : 'primary'"
                    :disabled="saving"
                    @click="toggleTenant(row)"
                  >
                    {{ row.tenant_status === 'active' ? '停用租户' : '启用租户' }}
                  </el-button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </section>
</template>
