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
  createModelRole,
  deleteModelConfig,
  deleteModelRole,
  fetchModelConfigs,
  revealModelConfigSecret,
  updateModelConfig,
  updateModelRole,
  updateModelRouting,
} from '../../services/consoleModels'
import type {
  ModelConfigCreateRequest,
  ModelConfigData,
  ModelConfigPatchRequest,
  ModelRoleBindingData,
  ModelSceneRouteData,
} from '../../types/modelConfig'
import { errorText } from '../../utils/errorText'
import {
  MODEL_VENDORS,
  referencedRolesOf,
  roleHint,
  roleOptions,
  vendorLabel,
} from '../../utils/modelsPage'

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

// ───────────────────────────────────────────────── 三层治理：场景路由 + 模型角色

const roles = computed<readonly string[]>(() => configsQuery.data.value?.roles ?? ['default'])
const roleBindings = computed<readonly ModelRoleBindingData[]>(() => {
  const fromApi = configsQuery.data.value?.role_bindings
  if (fromApi && fromApi.length > 0) return fromApi
  return roles.value.map((name) => {
    const matched = configs.value.find((cfg) => cfg.roles.includes(name))
    return {
      name,
      builtin: name === 'default',
      config_id: matched?.id ?? '',
      config_label: matched?.label ?? '',
      provider: matched?.provider ?? '',
      model: matched?.model ?? '',
      scenes: [],
    }
  })
})

const sceneRoutes = computed<readonly ModelSceneRouteData[]>(
  () => configsQuery.data.value?.scenes ?? [],
)

const pointers = reactive<Record<string, string>>({})
const roleDraft = reactive<Record<string, string>>({})
const sceneInitial = reactive<Record<string, string>>({})
const sceneDraft = reactive<Record<string, string>>({})
const rolesLoaded = ref(false)
const savingGovernance = ref(false)

const DEFAULT_SCENE_SENTINEL = '__default__'

function syncDraftsFromData(): void {
  const bindings = roleBindings.value
  for (const key of Object.keys(pointers)) delete pointers[key]
  for (const key of Object.keys(roleDraft)) delete roleDraft[key]
  for (const b of bindings) {
    pointers[b.name] = b.config_id || ''
    roleDraft[b.name] = b.config_id || ''
  }
  for (const key of Object.keys(sceneInitial)) delete sceneInitial[key]
  for (const key of Object.keys(sceneDraft)) delete sceneDraft[key]
  for (const s of sceneRoutes.value) {
    const val = s.role || DEFAULT_SCENE_SENTINEL
    sceneInitial[s.scene] = val
    sceneDraft[s.scene] = val
  }
}

watch(
  () => configsQuery.data.value,
  (data) => {
    if (data === undefined || rolesLoaded.value) return
    syncDraftsFromData()
    rolesLoaded.value = true
  },
  { immediate: true },
)

const dirtyRoles = computed<Array<{ name: string; config_id: string }>>(() => {
  const list: Array<{ name: string; config_id: string }> = []
  for (const b of roleBindings.value) {
    const nextVal = roleDraft[b.name] ?? ''
    const prevVal = pointers[b.name] ?? ''
    if (nextVal !== prevVal) {
      list.push({ name: b.name, config_id: nextVal })
    }
  }
  return list
})

const dirtyScenes = computed<Record<string, string>>(() => {
  const changes: Record<string, string> = {}
  for (const s of sceneRoutes.value) {
    const nextVal = sceneDraft[s.scene] ?? DEFAULT_SCENE_SENTINEL
    const prevVal = sceneInitial[s.scene] ?? DEFAULT_SCENE_SENTINEL
    if (nextVal !== prevVal) {
      changes[s.scene] = nextVal === DEFAULT_SCENE_SENTINEL ? '' : nextVal
    }
  }
  return changes
})

const pendingChangeCount = computed(
  () => dirtyRoles.value.length + Object.keys(dirtyScenes.value).length,
)
const hasUnsavedGovernance = computed(() => pendingChangeCount.value > 0)

function previewModelForScene(sceneKey: string): {
  effectiveRole: string
  configLabel: string
  provider: string
  model: string
} {
  const chosenRaw = sceneDraft[sceneKey] || DEFAULT_SCENE_SENTINEL
  const effectiveRole = chosenRaw === DEFAULT_SCENE_SENTINEL ? 'default' : chosenRaw
  const targetConfigId = roleDraft[effectiveRole] ?? pointers[effectiveRole] ?? ''
  const matched = configs.value.find((c) => c.id === targetConfigId)
  return {
    effectiveRole,
    configLabel: matched?.label ?? '',
    provider: matched?.provider ?? '',
    model: matched?.model ?? '',
  }
}

function resetGovernanceDraft(): void {
  syncDraftsFromData()
}

async function saveGovernance(): Promise<void> {
  if (!hasUnsavedGovernance.value) {
    ElMessage.info('模型角色与场景路由没有改动')
    return
  }

  savingGovernance.value = true
  try {
    for (const item of dirtyRoles.value) {
      await updateModelRole(item.name, { config_id: item.config_id })
    }
    if (Object.keys(dirtyScenes.value).length > 0) {
      await updateModelRouting({ routes: dirtyScenes.value })
    }
    ElMessage.success('已保存并热生效：下一次请求即按新角色与场景路由执行（无需重启）')
    rolesLoaded.value = false
    await queryClient.invalidateQueries({ queryKey: MODEL_CONFIGS_QUERY_KEY })
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    savingGovernance.value = false
  }
}

// ───────────────────────────────────────────────── 新增 / 删除模型角色

const roleDialogVisible = ref(false)
const savingNewRole = ref(false)
const newRoleDraft = reactive({ name: '', config_id: '' })

function openCreateRole(): void {
  newRoleDraft.name = ''
  newRoleDraft.config_id = ''
  roleDialogVisible.value = true
}

async function submitCreateRole(): Promise<void> {
  const cleaned = newRoleDraft.name.trim().toLowerCase()
  if (!cleaned) {
    ElMessage.warning('请填写角色名（如 fast / strong / judge）')
    return
  }
  savingNewRole.value = true
  try {
    await createModelRole({ name: cleaned, config_id: newRoleDraft.config_id })
    ElMessage.success(`已新增模型角色「${cleaned}」`)
    roleDialogVisible.value = false
    rolesLoaded.value = false
    await queryClient.invalidateQueries({ queryKey: MODEL_CONFIGS_QUERY_KEY })
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    savingNewRole.value = false
  }
}

async function removeRole(binding: ModelRoleBindingData): Promise<void> {
  if (binding.builtin || binding.scenes.length > 0) return
  try {
    await ElMessageBox.confirm(
      `确认删除自定义模型角色「${binding.name}」？`,
      '删除模型角色',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await deleteModelRole(binding.name)
    ElMessage.success(`已删除模型角色「${binding.name}」`)
    rolesLoaded.value = false
    await queryClient.invalidateQueries({ queryKey: MODEL_CONFIGS_QUERY_KEY })
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

function roleBadgeLabel(role: string): string {
  return role === 'default' ? 'default' : role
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
      <!-- 第一层（顶层视角）：业务场景路由 -->
      <section v-if="sceneRoutes.length > 0" class="card card-body space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="section-title">业务场景路由</h2>
              <span
                class="whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2 py-0.5 text-[11px] tabular-nums text-muted"
              >
                {{ sceneRoutes.length }} 个端点
              </span>
            </div>
            <p class="text-xs text-muted">
              为不同业务端点指派模型角色；选择「跟随 default」时自动回落默认角色，保存后立即热生效。
            </p>
          </div>
        </div>

        <div class="divide-y divide-line rounded-control border border-line bg-surface-muted/40">
          <div
            v-for="scene in sceneRoutes"
            :key="scene.scene"
            class="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
          >
            <div class="min-w-0 flex-1 space-y-0.5">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-sm font-medium text-ink">{{ scene.label }}</span>
                <code class="rounded bg-surface-sunken px-1.5 py-0.5 font-mono text-[11px] text-muted">
                  {{ scene.scene }}
                </code>
                <span
                  v-if="(sceneDraft[scene.scene] ?? '') !== (sceneInitial[scene.scene] ?? '')"
                  class="whitespace-nowrap text-[11px] font-medium text-indexing"
                >
                  待保存
                </span>
              </div>
              <p class="text-xs text-muted">{{ scene.description }}</p>
            </div>

            <div class="flex flex-wrap items-center gap-3 sm:shrink-0">
              <el-select
                v-model="sceneDraft[scene.scene]"
                size="small"
                class="!w-44"
                placeholder="选择角色"
              >
                <el-option :value="DEFAULT_SCENE_SENTINEL" label="跟随 default" />
                <el-option
                  v-for="r in roleBindings"
                  :key="r.name"
                  :value="r.name"
                  :label="r.builtin ? `${r.name}（默认）` : r.name"
                />
              </el-select>

              <!-- 实时生效模型预览徽章 -->
              <div
                class="flex min-w-[190px] items-center gap-1.5 rounded-pill border border-line bg-surface px-2.5 py-1 text-[11px] transition-colors duration-150"
                :title="`生效角色：${previewModelForScene(scene.scene).effectiveRole}`"
              >
                <span class="text-faint">→</span>
                <template v-if="previewModelForScene(scene.scene).model">
                  <span class="truncate font-mono font-medium text-ink">
                    {{ previewModelForScene(scene.scene).model }}
                  </span>
                  <span class="shrink-0 text-faint">
                    · {{ vendorLabel(previewModelForScene(scene.scene).provider) }}
                  </span>
                </template>
                <span v-else class="text-muted">回落 .env 默认配置</span>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- 第二层：模型角色管理 -->
      <section class="card card-body space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="space-y-0.5">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="section-title">模型角色</h2>
              <span
                class="whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2 py-0.5 text-[11px] tabular-nums text-muted"
              >
                {{ roleBindings.length }} 个角色
              </span>
            </div>
            <p class="text-xs text-muted">
              内置 <code class="font-mono text-ink">default</code> 角色不可删除；可按需新增自定义角色（如 <code class="font-mono text-ink">fast</code>、<code class="font-mono text-ink">judge</code>），多个角色可指向同一条模型凭证。
            </p>
          </div>

          <el-button size="small" class="pressable" @click="openCreateRole">
            + 新增角色
          </el-button>
        </div>

        <div v-if="loading" class="h-14 animate-pulse rounded-control bg-surface-sunken" />

        <div v-else class="space-y-2.5">
          <div
            v-for="binding in roleBindings"
            :key="binding.name"
            class="flex flex-col gap-3 rounded-control border border-line bg-surface-muted/60 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
          >
            <div class="min-w-0 space-y-1">
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="whitespace-nowrap rounded-pill border border-accent/25 bg-accent-soft px-2.5 py-0.5 font-mono text-xs font-semibold text-accent"
                >
                  {{ binding.name }}
                </span>
                <span
                  v-if="binding.builtin"
                  class="whitespace-nowrap rounded-pill border border-line bg-surface px-2 py-0.5 text-[11px] text-muted"
                >
                  内置 · 不可删除
                </span>
                <span
                  v-for="sc in binding.scenes"
                  :key="sc"
                  class="whitespace-nowrap rounded-pill border border-queued-border bg-queued-bg px-2 py-0.5 font-mono text-[11px] text-queued"
                >
                  {{ sc }}
                </span>
                <span
                  v-if="(roleDraft[binding.name] ?? '') !== (pointers[binding.name] ?? '')"
                  class="whitespace-nowrap text-[11px] font-medium text-indexing"
                >
                  待保存
                </span>
              </div>
              <p class="text-xs text-muted">
                {{ binding.builtin ? roleHint(binding.name) : `自定义模型角色，可被任意业务场景路由引用。` }}
              </p>
            </div>

            <div class="flex w-full shrink-0 items-center gap-2 sm:w-auto">
              <el-select
                v-model="roleDraft[binding.name]"
                size="small"
                class="!w-full sm:!w-72"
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

              <el-tooltip
                v-if="!binding.builtin"
                :content="
                  binding.scenes.length > 0
                    ? `仍被场景 ${binding.scenes.join('、')} 引用，请先在上方解除引用`
                    : '删除自定义角色'
                "
                placement="top"
              >
                <span>
                  <el-button
                    size="small"
                    type="danger"
                    plain
                    :disabled="binding.scenes.length > 0"
                    @click="removeRole(binding)"
                  >
                    删除
                  </el-button>
                </span>
              </el-tooltip>
            </div>
          </div>

          <p v-if="options.length === 1" class="text-xs text-muted">
            还没有任何模型配置，当前所有调用均回落 .env。
          </p>
        </div>
      </section>

      <!-- 第三层：模型凭证池（4 列主表） -->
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

    <!-- 新增自定义模型角色弹窗 -->
    <el-dialog
      v-model="roleDialogVisible"
      append-to-body
      title="新增模型角色"
      width="min(460px, 94vw)"
      :close-on-click-modal="false"
    >
      <div class="space-y-4 text-sm">
        <label class="flex flex-col gap-1.5">
          <span class="field-label">角色名称</span>
          <el-input
            v-model="newRoleDraft.name"
            maxlength="32"
            placeholder="小写字母开头，例如：fast / strong / judge"
          />
        </label>

        <label class="flex flex-col gap-1.5">
          <span class="field-label">绑定模型配置</span>
          <el-select v-model="newRoleDraft.config_id" class="!w-full" placeholder="选择模型配置">
            <el-option
              v-for="option in options"
              :key="option.value"
              :value="option.value"
              :label="option.label"
            />
          </el-select>
        </label>
      </div>
      <template #footer>
        <el-button @click="roleDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingNewRole" @click="submitCreateRole">
          创建角色
        </el-button>
      </template>
    </el-dialog>

    <!-- 底部悬浮保存条（.glass-chrome，低频空间过渡） -->
    <Transition name="float-save-bar">
      <div
        v-if="hasUnsavedGovernance"
        class="glass-chrome fixed bottom-5 left-1/2 z-40 flex w-[min(560px,92vw)] -translate-x-1/2 items-center justify-between gap-3 rounded-pill border px-4 py-2.5"
        role="status"
      >
        <div class="flex items-center gap-2 text-xs">
          <span class="h-2 w-2 rounded-full bg-indexing" />
          <span class="font-medium text-ink tabular-nums">
            有 {{ pendingChangeCount }} 项角色 / 路由改动待保存
          </span>
        </div>
        <div class="flex items-center gap-2">
          <el-button size="small" :disabled="savingGovernance" @click="resetGovernanceDraft">
            重置
          </el-button>
          <el-button
            type="primary"
            size="small"
            class="pressable"
            :loading="savingGovernance"
            @click="saveGovernance"
          >
            保存并热生效
          </el-button>
        </div>
      </div>
    </Transition>
  </section>
</template>

<style scoped>
.float-save-bar-enter-active,
.float-save-bar-leave-active {
  transition:
    opacity var(--dur-panel) var(--ease-out),
    transform var(--dur-panel) var(--ease-out);
}
.float-save-bar-enter-from,
.float-save-bar-leave-to {
  opacity: 0;
  transform: translate(-50%, 12px);
}
@media (prefers-reduced-motion: reduce) {
  .float-save-bar-enter-from,
  .float-save-bar-leave-to {
    transform: translate(-50%, 0);
  }
}
</style>
