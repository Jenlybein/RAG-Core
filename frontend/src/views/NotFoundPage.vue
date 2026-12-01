<script setup lang="ts">
/**
 * 404 页：清晰区分「路径不存在」与「系统故障」，提供按角色感知的返回入口。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { CONSOLE_ME_QUERY_KEY, fetchMe } from '../services/console'
import { homePathFor } from '../utils/access'

const route = useRoute()
const router = useRouter()

const meQuery = useQuery({
  queryKey: CONSOLE_ME_QUERY_KEY,
  queryFn: fetchMe,
  staleTime: 10_000,
  retry: false,
})

const homePath = computed(() => homePathFor(meQuery.data.value?.account.role))

function goHome(): void {
  void router.push(homePath.value)
}

function goBack(): void {
  if (window.history.length > 1) {
    router.back()
  } else {
    void router.push(homePath.value)
  }
}
</script>

<template>
  <div class="mx-auto my-12 max-w-lg">
    <section class="card card-body py-12 text-center sm:py-14">
      <p
        class="font-mono text-[52px] font-semibold leading-none tracking-tight text-line-strong"
        aria-hidden="true"
      >
        404
      </p>
      <h1 class="mt-4 text-[20px] font-semibold tracking-tight text-ink">
        这个地址没有对应页面
      </h1>
      <p class="mx-auto mt-2.5 max-w-sm text-[13.5px] leading-relaxed text-muted">
        路径 <code class="mono-tag">{{ route.fullPath }}</code> 不在控制台的路由表中。
      </p>

      <div class="mt-7 flex flex-wrap justify-center gap-2.5">
        <el-button type="primary" @click="goHome">回到工作台</el-button>
        <el-button @click="goBack">返回上一页</el-button>
      </div>
    </section>
  </div>
</template>
