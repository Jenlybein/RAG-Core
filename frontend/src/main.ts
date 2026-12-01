import { VueQueryPlugin } from '@tanstack/vue-query'
import ElementPlus, { ElMessage } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import 'element-plus/theme-chalk/dark/css-vars.css'
import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import { queryClient } from './lib/queryClient'
import { initTheme } from './lib/theme'
import router from './router'
import './styles/tokens.css'
import './styles/main.css'

// 主题在挂载前落定，避免深色系统首帧闪浅色。
initTheme()

let mounted = false

function renderBootFailure(title: string, detail: string): void {
  const host = document.getElementById('app')
  if (host === null) return
  const dark =
    document.documentElement.dataset.theme === 'dark' ||
    (window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false)
  host.innerHTML = ''
  const panel = document.createElement('div')
  panel.setAttribute('role', 'alert')
  panel.style.cssText =
    `max-width:44rem;margin:12vh auto;padding:28px;border:1px solid ${dark ? '#303641' : '#dde2ea'};border-radius:16px;` +
    `background:${dark ? '#161b22' : '#fff'};box-shadow:0 4px 24px rgba(0,0,0,${dark ? '0.45' : '0.12'});` +
    `font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',sans-serif;color:${dark ? '#f0f3f7' : '#111827'};`
  const heading = document.createElement('h1')
  heading.textContent = title
  heading.style.cssText = 'margin:0 0 8px;font-size:20px;font-weight:600;letter-spacing:-0.02em;'
  const hint = document.createElement('p')
  hint.textContent =
    '页面没能启动。把下面这段原文发给开发同学；硬刷新（Ctrl+Shift+R）通常能解决缓存导致的这类问题。'
  hint.style.cssText = `margin:0 0 16px;font-size:13px;line-height:1.6;color:${dark ? '#8b949e' : '#525b69'};`
  const pre = document.createElement('pre')
  pre.textContent = detail
  pre.style.cssText =
    `margin:0;padding:14px;border-radius:10px;background:${dark ? '#11151c' : '#f7f8fa'};border:1px solid ${dark ? '#303641' : '#dde2ea'};` +
    `font-size:12px;line-height:1.55;white-space:pre-wrap;word-break:break-word;color:${dark ? '#f87171' : '#b91c1c'};` +
    "font-family:ui-monospace,'SF Mono',Menlo,Consolas,monospace;"
  panel.append(heading, hint, pre)
  host.append(panel)
}

function describe(reason: unknown): string {
  if (reason instanceof Error) return `${reason.name}: ${reason.message}\n${reason.stack ?? ''}`.trim()
  if (typeof reason === 'string') return reason
  try {
    return JSON.stringify(reason, null, 2)
  } catch {
    return String(reason)
  }
}

window.addEventListener('error', (event) => {
  if (event.error === undefined || event.error === null) return
  if (!mounted) {
    renderBootFailure('调试台启动失败', describe(event.error))
  } else {
    ElMessage.error(event.error instanceof Error ? event.error.message : '页面发生未捕获异常')
  }
})

window.addEventListener('unhandledrejection', (event) => {
  if (!mounted) {
    renderBootFailure('调试台启动失败', describe(event.reason))
  } else {
    const msg = event.reason instanceof Error ? event.reason.message : String(event.reason)
    if (msg) ElMessage.error(msg)
  }
})

const app = createApp(App)

app.config.errorHandler = (error) => {
  if (!mounted) {
    renderBootFailure('页面渲染出错', describe(error))
  } else {
    ElMessage.error(error instanceof Error ? error.message : '页面渲染出错')
  }
}

app.use(createPinia())
app.use(router)
app.use(VueQueryPlugin, { queryClient })
app.use(ElementPlus, { locale: zhCn })

// 先等待首个路由守卫落定再挂载：避免 START_LOCATION 短暂挂载 AppHeader 触发多余的 `/console/me`。
router
  .isReady()
  .then(() => {
    app.mount('#app')
    mounted = true
  })
  .catch((error) => {
    renderBootFailure('调试台启动失败', describe(error))
  })
