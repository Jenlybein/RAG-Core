<script setup lang="ts">
/**
 * 登录页：账号 + 口令换服务端 HttpOnly 会话。
 * 登录成功后将 `/console/me` 写入共享 `queryClient` 缓存，避免跳转后壳层与守卫再发 2 次冗余请求。
 */
import { useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ThemeSwitch from '../components/ThemeSwitch.vue'
import { ApiError } from '../lib/envelope'
import { CONSOLE_ME_QUERY_KEY, fetchMe, submitLogin } from '../services/console'
import { homePathFor } from '../utils/access'

const route = useRoute()
const router = useRouter()
const queryClient = useQueryClient()

const username = ref('')
const password = ref('')
const busy = ref(false)
const checking = ref(false)
const errorText = ref('')

const backendOffline = computed(() => route.query.offline === '1')

function failureText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === 20010) return '账号或口令不对'
    if (error.code === 20005) return '尝试过于频繁，请稍后再试'
    return error.message
  }
  return error instanceof Error ? error.message : String(error)
}

async function retryConnectivity(): Promise<void> {
  checking.value = true
  errorText.value = ''
  try {
    const me = await fetchMe()
    queryClient.setQueryData(CONSOLE_ME_QUERY_KEY, me)
    await router.replace(homePathFor(me.account.role))
  } catch (error) {
    if (error instanceof ApiError && error.code === 20010) {
      // 后端已恢复连通，只是未登录：清掉 offline 标记
      await router.replace({ path: '/login', query: {} })
    } else {
      errorText.value = `后端仍无法连接：${failureText(error)}`
    }
  } finally {
    checking.value = false
  }
}

async function submit(): Promise<void> {
  errorText.value = ''
  if (username.value.trim() === '' || password.value === '') {
    errorText.value = '请填写账号与口令'
    return
  }

  busy.value = true
  try {
    await submitLogin(username.value, password.value)
  } catch (error) {
    errorText.value = failureText(error)
    busy.value = false
    return
  }

  try {
    const me = await fetchMe()
    queryClient.setQueryData(CONSOLE_ME_QUERY_KEY, me)
    await router.replace(homePathFor(me.account.role))
  } catch (error) {
    errorText.value = `登录已通过，但读取当前账号失败：${failureText(error)}`
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="relative grid min-h-dvh place-items-center px-4 py-12">
    <div class="fixed right-5 top-5 z-10">
      <ThemeSwitch />
    </div>

    <div class="w-full max-w-[400px] space-y-4">
      <div
        v-if="backendOffline"
        role="alert"
        aria-live="assertive"
        class="callout callout--fail flex items-center justify-between gap-3"
      >
        <span>后端服务暂时无法连接，请确认 API 容器运行状态。</span>
        <el-button size="small" :loading="checking" @click="retryConnectivity">重新检测</el-button>
      </div>

      <section class="card px-7 py-8 sm:px-8">
        <div class="flex items-center gap-3">
          <span
            class="grid h-10 w-10 shrink-0 place-items-center rounded-[12px] bg-accent text-base font-semibold text-white shadow-sm"
            aria-hidden="true"
            >R</span
          >
          <div>
            <p class="text-[15px] font-semibold tracking-tight text-ink">RAG-Core</p>
            <p class="text-xs text-muted">检索与知识库控制台</p>
          </div>
        </div>

        <h1 class="mt-6 text-[22px] font-semibold tracking-tight text-ink">登录工作台</h1>

        <form class="mt-6 space-y-4" @submit.prevent="submit">
          <label class="block">
            <span class="field-label mb-1.5 block">账号</span>
            <el-input
              v-model="username"
              size="large"
              placeholder="请输入账号"
              autocomplete="username"
              autocapitalize="none"
              autocorrect="off"
              spellcheck="false"
              :disabled="busy"
            />
          </label>

          <label class="block">
            <span class="field-label mb-1.5 block">口令</span>
            <el-input
              v-model="password"
              size="large"
              type="password"
              show-password
              placeholder="请输入口令"
              autocomplete="current-password"
              :disabled="busy"
            />
          </label>

          <p
            v-if="errorText !== ''"
            role="alert"
            aria-live="assertive"
            class="callout callout--fail"
          >
            {{ errorText }}
          </p>

          <el-button
            type="primary"
            native-type="submit"
            size="large"
            class="!mt-6 w-full"
            :loading="busy"
          >
            登录
          </el-button>
        </form>
      </section>
    </div>
  </div>
</template>
