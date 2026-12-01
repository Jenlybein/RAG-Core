<script setup lang="ts">
/**
 * 模型配置页：顶部「当前模型路由」聚光卡片 + 4 列精简模型配置表 + 增删改与一次性明文查看。
 *
 * 1. **列表与表单里的 Key 永远 masked**。明文只从「显示 Key 原文」弹窗出一次，关闭即丢弃；
 * 2. **删除被引用的配置由后端 20015 兜底**：单独取 `ApiError.backendMsg` 展示原文并指明下一步；
 * 3. **角色指向保存走配置中台**（`PATCH /console/settings?dry_run=false`）；
 * 4. **「不指向（回落 .env）」是下拉里的第一项**，方便管理员随时撤销指向。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'

import PageHeader from '../../components/PageHeader.vue'
import { ApiError } from '../../lib/envelope'
import {
  MODEL_CONFIGS_QUERY_KEY,
  createModelConfig,
  deleteModelConfig,
  fetchModelConfigs,
  revealModelConfigSecret,
  updateModelConfig,
} from '../../services/consoleModels'
import { updateSettings } from '../../services/consoleSettings'
import type {
  ModelConfigCreateRequest,
  ModelConfigData,
  ModelConfigPatchRequest,
} from '../../types/modelConfig'
import { errorText } from '../../utils/errorText'
import {
  MODEL_VENDORS,
  referencedRolesOf,
  roleHint,
  roleOptions,
  vendorLabel,
} from '../../utils/modelsPage'
import { ROLE_POINTER_PREFIX } from '../../utils/settingsTier'

const queryClient = useQueryClient()

const configsQuery = useQuery({
  queryKey: MODEL_CONFIGS_QUERY_KEY,
  queryFn: fetchModelConfigs,
})

const configs = computed(() => configsQuery.data.value?.items ?? [])
const loading = computed(() => configsQuery.isPending.value)
const loadError = computed(() =>
  configsQuery.isError.value ? errorText(configsQuery.error.value) : '',
)

const options = computed(() => roleOptions(configs.value))

// ───────────────────────────────────────────────── 当前模型路由（角色指向）

const roles = computed<readonly string[]>(() => configsQuery.data.value?.roles ?? [])
const pointers = reactive<Record<string, string>>({})
const roleDraft = reactive<Record<string, string>>({})
const rolesLoaded = ref(false)
const savingRoles = ref(false)

function pointersFrom(
  items: readonly ModelConfigData[],
  knownRoles: readonly string[],
): Record<string, string> {
  const result: Record<string, string> = {}
  for (const role of knownRoles) result[role] = ''
  for (const config of items) {
    for (const role of referencedRolesOf(config, knownRoles)) {
      result[role] = config.id
    }
  }
  return result
}

watch(
  () => configsQuery.data.value,
  (data) => {
    if (data === undefined || rolesLoaded.value) return
    const current = pointersFrom(data.items, data.roles)
    Object.assign(pointers, current)
    Object.assign(roleDraft, current)
    rolesLoaded.value = true
  },
  { immediate: true },
)

const roleChanges = computed<Record<string, string>>(() => {
  const values: Record<string, string> = {}
  for (const role of roles.value) {
    if (roleDraft[role] !== pointers[role]) {
      values[`${ROLE_POINTER_PREFIX}${role}`] = roleDraft[role]
    }
  }
  return values
})

const roleDirty = computed(() => Object.keys(roleChanges.value).length > 0)

function resetRoleDraft(): void {
  for (const role of roles.value) {
    roleDraft[role] = pointers[role] ?? ''
  }
}

async function saveRoles(): Promise<void> {
  if (!roleDirty.value) {
    ElMessage.info('角色指向没有改动，未发送请求')
    return
  }

  savingRoles.value = true
  try {
    await updateSettings(roleChanges.value, false)
    ElMessage.success('已保存：下一次模型装配即按新指向（读指针不走缓存，不需要重启）')
    rolesLoaded.value = false
    await queryClient.invalidateQueries({ queryKey: MODEL_CONFIGS_QUERY_KEY })
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    savingRoles.value = false
  }
}

function roleBadgeLabel(role: string): string {
  return role === 'default' ? '当前默认' : role
}

// ───────────────────────────────────────────────── 新增 / 编辑

const dialogVisible = ref(false)
const dialogMode = ref<'create' | 'edit'>('create')
const editingConfig = ref<ModelConfigData | null>(null)
const saving = ref(false)

function emptyDraft(): ModelConfigCreateRequest {
  return { label: '', provider: MODEL_VENDORS[0], base_url: '', model: '', api_key: '' }
}

const draft = reactive<ModelConfigCreateRequest>(emptyDraft())

function openCreate(): void {
  Object.assign(draft, emptyDraft())
  editingConfig.value = null
  dialogMode.value = 'create'
  dialogVisible.value = true
}

function openEdit(config: ModelConfigData): void {
  Object.assign(draft, {
    label: config.label,
    provider: config.provider,
    base_url: config.base_url,
    model: config.model,
    // 留空 = 不修改，避免把打码串写回覆盖真实 Key
    api_key: '',
  })
  editingConfig.value = config
  dialogMode.value = 'edit'
  dialogVisible.value = true
}

function validateDraft(): string | null {
  if (draft.label.trim() === '') return '备注名不能为空（它用来区分生产与备用）'
  if (draft.model.trim() === '') return '模型名不能为空'
  if (!MODEL_VENDORS.includes(draft.provider)) {
    return '供应商只能从预设里选；自定义端点请填 base_url'
  }
  return null
}

function buildPatch(config: ModelConfigData): ModelConfigPatchRequest {
  const patch: ModelConfigPatchRequest = {}
  const label = draft.label.trim()
  const model = draft.model.trim()
  const baseUrl = draft.base_url.trim()
  const apiKey = draft.api_key.trim()

  if (label !== config.label) patch.label = label
  if (draft.provider !== config.provider) patch.provider = draft.provider
  if (model !== config.model) patch.model = model
  if (baseUrl !== config.base_url) patch.base_url = baseUrl
  if (apiKey !== '') patch.api_key = apiKey

  return patch
}

async function saveConfig(): Promise<void> {
  const invalid = validateDraft()
  if (invalid !== null) {
    ElMessage.warning(invalid)
    return
  }

  saving.value = true
  try {
    if (dialogMode.value === 'create') {
      await createModelConfig({
        label: draft.label.trim(),
        provider: draft.provider,
        base_url: draft.base_url.trim(),
        model: draft.model.trim(),
        api_key: draft.api_key.trim(),
      })
      ElMessage.success('已新增：角色指向它之后，下一次模型装配即使用这条配置')
    } else {
      const config = editingConfig.value
      if (config === null) return
      const patch = buildPatch(config)
      if (Object.keys(patch).length === 0) {
        ElMessage.info('没有改动，未发送请求')
        return
      }
      await updateModelConfig(config.id, patch)
      ElMessage.success('已保存：下一次模型装配即按新配置')
    }

    dialogVisible.value = false
    rolesLoaded.value = false
    await queryClient.invalidateQueries({ queryKey: MODEL_CONFIGS_QUERY_KEY })
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    saving.value = false
  }
}

// ───────────────────────────────────────────────── 删除

async function remove(config: ModelConfigData): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认删除模型配置「${config.label}」？删除不可撤销。` +
        '若仍有模型角色（如 default）指向它，后端会拒绝并提示先改指向。',
      '删除模型配置',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  try {
    await deleteModelConfig(config.id)
    ElMessage.success('模型配置已删除')
    rolesLoaded.value = false
    await queryClient.invalidateQueries({ queryKey: MODEL_CONFIGS_QUERY_KEY })
  } catch (error) {
    if (error instanceof ApiError && error.code === 20015) {
      await ElMessageBox.alert(
        `后端原文：${error.backendMsg}\n\n` +
          '先改角色指向：在页面上方「当前模型路由」区块把 default 等角色改成别的配置，' +
          '或选「不指向（回落 .env）」，再回来删除。',
        '仍被角色引用，不能删除',
        { type: 'warning', confirmButtonText: '知道了' },
      )
      return
    }
    ElMessage.error(errorText(error))
  }
}

// ───────────────────────────────────────────────── 显示 Key 原文 + 一键复制

const secretVisible = ref(false)
const secretValue = ref('')
const secretConfig = ref<ModelConfigData | null>(null)
const secretCopied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

function clearCopyTimer(): void {
  if (copyTimer !== null) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
}

async function copySecret(): Promise<void> {
  if (secretValue.value === '') return
  try {
    await navigator.clipboard.writeText(secretValue.value)
    clearCopyTimer()
    secretCopied.value = true
    copyTimer = setTimeout(() => {
      secretCopied.value = false
      copyTimer = null
    }, 2000)
  } catch {
    ElMessage.error('复制失败，请手动选中复制')
  }
}

async function reveal(config: ModelConfigData): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确认显示「${config.label}」的 Key 明文？` +
        '明文只显示这一次，查看动作会写进审计日志。',
      '显示 Key 原文',
      { type: 'warning', confirmButtonText: '显示原文', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  try {
    const data = await revealModelConfigSecret(config.id)
    secretConfig.value = config
    secretValue.value = data.api_key
    secretCopied.value = false
    secretVisible.value = true
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

function onSecretClosed(): void {
  clearCopyTimer()
  secretCopied.value = false
  secretValue.value = ''
  secretConfig.value = null
}

function onMoreCommand(command: string, config: ModelConfigData): void {
  if (command === 'reveal') {
    void reveal(config)
  } else if (command === 'delete') {
    void remove(config)
  }
}

async function refresh(): Promise<void> {
  rolesLoaded.value = false
  await configsQuery.refetch()
}

onBeforeUnmount(() => {
  clearCopyTimer()
})
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="模型配置" subtitle="管理平台可用的大模型接入凭证，并指定默认路由指向。">
      <template #badge>
        <span
          v-if="configs.length > 0"
          class="whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2.5 py-0.5 text-xs tabular-nums text-muted"
        >
          {{ configs.length }} 条配置
        </span>
      </template>
      <template #actions>
        <el-button size="small" :loading="configsQuery.isFetching.value" @click="refresh">
          刷新
        </el-button>
        <el-button type="primary" size="small" @click="openCreate">新增模型配置</el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
      <p>模型配置读取失败：{{ loadError }}</p>
      <el-button size="small" @click="refresh">重试</el-button>
    </div>

    <template v-else>
      <!-- 顶部聚光卡片：当前模型路由 -->
      <section class="card card-body space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="section-title">当前模型路由</h2>
              <span
                v-if="roleDirty"
                class="whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
              >
                有未保存改动
              </span>
            </div>
            <p class="text-xs text-muted">
              切换路由指向立即生效（不走缓存，无需重启）；选「不指向」将回落到部署期 .env 配置。
            </p>
          </div>

          <div v-if="roleDirty" class="flex items-center gap-2">
            <el-button size="small" :disabled="savingRoles" @click="resetRoleDraft">
              重置
            </el-button>
            <el-button
              type="primary"
              size="small"
              :loading="savingRoles"
              @click="saveRoles"
            >
              保存指向
            </el-button>
          </div>
        </div>

        <div v-if="loading" class="h-14 animate-pulse rounded-control bg-surface-sunken" />

        <div v-else-if="roles.length === 0" class="text-xs text-muted">
          暂无可配置的模型角色。
        </div>

        <div v-else class="space-y-3">
          <div
            v-for="role in roles"
            :key="role"
            class="flex flex-col gap-3 rounded-control border border-line bg-surface-muted/70 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between"
          >
            <div class="min-w-0 space-y-1">
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="whitespace-nowrap rounded-pill border border-accent/25 bg-accent-soft px-2.5 py-0.5 font-mono text-xs font-semibold text-accent"
                >
                  {{ role }}
                </span>
                <span
                  v-if="roleDraft[role] !== pointers[role]"
                  class="whitespace-nowrap text-[11px] font-medium text-indexing"
                >
                  已修改
                </span>
              </div>
              <p class="text-xs leading-relaxed text-muted">
                {{ roleHint(role) }}
              </p>
            </div>

            <div class="w-full shrink-0 sm:w-80">
              <el-select
                v-model="roleDraft[role]"
                class="!w-full"
                :disabled="options.length === 1"
                placeholder="选择模型配置"
              >
                <el-option
                  v-for="option in options"
                  :key="option.value"
                  :value="option.value"
                  :label="option.label"
                />
              </el-select>
            </div>
          </div>

          <p v-if="options.length === 1" class="text-xs text-muted">
            还没有任何模型配置，当前所有调用均回落 .env。
          </p>
        </div>
      </section>

      <!-- 模型接入列表：4 列宽敞布局 -->
      <section class="card card-body">
        <div v-if="loading" class="space-y-3 py-2">
          <div
            v-for="n in 3"
            :key="n"
            class="flex items-center justify-between gap-4 rounded-control border border-line bg-surface-muted/50 px-4 py-3.5"
          >
            <div class="h-4 w-36 animate-pulse rounded bg-surface-sunken" />
            <div class="h-4 w-44 animate-pulse rounded bg-surface-sunken" />
            <div class="h-4 w-52 animate-pulse rounded bg-surface-sunken" />
            <div class="h-6 w-24 animate-pulse rounded bg-surface-sunken" />
          </div>
        </div>

        <div v-else-if="configs.length === 0" class="py-10 text-center">
          <p class="text-[15px] font-semibold text-ink">还没有模型配置</p>
          <p class="mt-1.5 text-xs text-muted">
            新增模型配置后，可在上方「当前模型路由」中切换启用。
          </p>
          <el-button type="primary" size="small" class="!mt-4" @click="openCreate">
            新增模型配置
          </el-button>
        </div>

        <div v-else class="overflow-x-auto">
          <table class="min-w-full text-sm">
            <thead>
              <tr>
                <th class="th-label px-3 py-2.5 text-left">配置</th>
                <th class="th-label px-3 py-2.5 text-left">供应商 / 模型</th>
                <th class="th-label px-3 py-2.5 text-left">接入地址 &amp; Key</th>
                <th class="th-label w-[150px] whitespace-nowrap px-3 py-2.5 text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="config in configs"
                :key="config.id"
                class="border-t border-line align-middle transition-colors duration-150 hover:bg-surface-muted/60"
              >
                <!-- 配置：备注名 + 路由激活胶囊 + 短 ID -->
                <td class="px-3 py-3.5">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="font-medium text-ink">{{ config.label }}</span>
                    <span
                      v-for="role in referencedRolesOf(config, roles)"
                      :key="role"
                      class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-accent/25 bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent"
                    >
                      {{ roleBadgeLabel(role) }}
                    </span>
                  </div>
                  <p class="mt-0.5 font-mono text-[11px] text-faint" :title="config.id">
                    {{ config.id.length > 12 ? `${config.id.slice(0, 12)}…` : config.id }}
                  </p>
                </td>

                <!-- 供应商 / 模型 -->
                <td class="px-3 py-3.5">
                  <div class="space-y-1">
                    <span
                      class="inline-flex whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2 py-0.5 text-[11px] font-medium text-muted"
                    >
                      {{ vendorLabel(config.provider) }}
                    </span>
                    <p class="font-mono text-xs text-ink">{{ config.model }}</p>
                  </div>
                </td>

                <!-- 接入地址 & Key：单行截断 + tooltip，拒绝 break-all 竖排 -->
                <td class="max-w-[300px] px-3 py-3.5">
                  <div class="space-y-1">
                    <p
                      v-if="config.base_url !== ''"
                      class="truncate font-mono text-xs text-ink"
                      :title="config.base_url"
                    >
                      {{ config.base_url }}
                    </p>
                    <p v-else class="text-xs text-faint">默认官方地址</p>
                    <p class="truncate font-mono text-[11px] text-muted">
                      {{ config.api_key === '' ? '—（未填 Key）' : config.api_key }}
                    </p>
                  </div>
                </td>

                <!-- 操作：单行「编辑」+「更多」下拉，永不阶梯折行 -->
                <td class="w-[150px] whitespace-nowrap px-3 py-3.5 text-right">
                  <div class="inline-flex items-center justify-end gap-2">
                    <el-button size="small" @click="openEdit(config)">编辑</el-button>
                    <el-dropdown
                      trigger="click"
                      placement="bottom-end"
                      @command="(cmd: string) => onMoreCommand(cmd, config)"
                    >
                      <el-button size="small">更多</el-button>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item command="reveal">显示 Key 原文</el-dropdown-item>
                          <el-dropdown-item command="delete" divided>
                            <span class="text-fail">删除配置</span>
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <!-- 新增 / 编辑模型配置弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      append-to-body
      :title="dialogMode === 'create' ? '新增模型配置' : '编辑模型配置'"
      width="min(600px, 94vw)"
      :close-on-click-modal="false"
    >
      <div class="space-y-4 text-sm" autocomplete="off">
        <label class="flex flex-col gap-1.5">
          <span class="field-label">备注名</span>
          <el-input
            v-model="draft.label"
            maxlength="128"
            autocomplete="off"
            placeholder="例如：生产 / 备用"
          />
        </label>

        <div class="grid gap-4 sm:grid-cols-2">
          <label class="flex flex-col gap-1.5">
            <span class="field-label">供应商</span>
            <el-select v-model="draft.provider" class="!w-full">
              <el-option
                v-for="provider in MODEL_VENDORS"
                :key="provider"
                :value="provider"
                :label="vendorLabel(provider)"
              />
            </el-select>
          </label>

          <label class="flex flex-col gap-1.5">
            <span class="field-label">模型名</span>
            <el-input
              v-model="draft.model"
              maxlength="128"
              autocomplete="off"
              placeholder="例如：deepseek-v4-pro"
            />
          </label>
        </div>

        <label class="flex flex-col gap-1.5">
          <span class="field-label">接入地址（可选）</span>
          <el-input
            v-model="draft.base_url"
            maxlength="255"
            autocomplete="off"
            placeholder="留空 = 用该供应商的默认地址"
          />
        </label>

        <label class="flex flex-col gap-1.5">
          <span class="field-label">API Key</span>
          <el-input
            v-model="draft.api_key"
            type="password"
            show-password
            maxlength="255"
            autocomplete="new-password"
            :placeholder="
              dialogMode === 'edit'
                ? `留空 = 不修改（当前 ${editingConfig?.api_key || '未填'}）`
                : '可留空，之后再填'
            "
          />
        </label>
      </div>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveConfig">保存</el-button>
      </template>
    </el-dialog>

    <!-- 明文 Key 展示弹窗：明暗双模高对比度 + 一键复制 -->
    <el-dialog
      v-model="secretVisible"
      append-to-body
      title="Key 明文（只显示这一次）"
      width="min(600px, 94vw)"
      :close-on-click-modal="false"
      @closed="onSecretClosed"
    >
      <div class="space-y-3 text-sm">
        <p class="text-muted">
          配置「<span class="font-medium text-ink">{{ secretConfig?.label ?? '' }}</span>」的明文 Key（关闭窗口后立即丢弃）：
        </p>

        <div
          v-if="secretValue !== ''"
          class="flex items-start justify-between gap-3 rounded-control border border-indexing-border bg-indexing-bg px-3.5 py-3 text-ink"
        >
          <code class="min-w-0 flex-1 break-all font-mono text-xs leading-relaxed text-ink">
            {{ secretValue }}
          </code>
          <el-button size="small" class="shrink-0" @click="copySecret">
            {{ secretCopied ? '已复制' : '复制' }}
          </el-button>
        </div>

        <p
          v-else
          class="rounded-control border border-line bg-surface-sunken px-3.5 py-2.5 text-sm text-muted"
        >
          这条配置还没有填 Key。
        </p>
      </div>

      <template #footer>
        <el-button type="primary" @click="secretVisible = false">关闭并丢弃</el-button>
      </template>
    </el-dialog>
  </section>
</template>
