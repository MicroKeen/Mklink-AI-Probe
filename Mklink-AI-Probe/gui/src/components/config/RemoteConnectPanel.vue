<script setup lang="ts">
import { ref } from 'vue'
import { displayError } from '../../lib/requestError'
import { openRemoteDashboard } from './remoteDashboard'
import { tr } from '../../composables/useLanguage'
const url = ref('ws://')
const token = ref('')
const busy = ref(false)
const error = ref('')
const opened = ref(false)
async function connect() {
  if (busy.value) return
  busy.value = true
  opened.value = false
  error.value = ''
  try {
    await openRemoteDashboard({ url: url.value.trim(), token: token.value }, undefined, () => { token.value = '' })
    opened.value = true
  } catch (e: any) { error.value = displayError(e) }
  finally { busy.value = false }
}
</script>
<template>
  <section class="remote-connect panel" data-testid="remote-connect-panel">
    <h3>{{ tr('连接远端下载器', 'Connect to a remote probe') }}</h3>
    <p>{{ tr('输入另一台电脑提供的服务地址和令牌，打开现有仪表盘操作远端。每个窗口固定绑定远端下载器，不改变本地仪表盘。', 'Enter the service address and token from the other computer. A separate dashboard stays bound to that remote probe; the local dashboard is unchanged.') }}</p>
    <form @submit.prevent="connect">
      <label>{{ tr('服务地址', 'Service address') }}<input v-model="url" data-testid="remote-connect-url" placeholder="ws://192.168.1.20:8766" required :disabled="busy" /></label>
      <label>{{ tr('访问令牌', 'Access token') }}<input v-model="token" data-testid="remote-connect-token" type="password" autocomplete="off" required :disabled="busy" /></label>
      <button class="btn btn-primary" :disabled="busy">{{ busy ? tr('正在连接…', 'Connecting…') : tr('连接并打开远程仪表盘', 'Connect and open remote dashboard') }}</button>
    </form>
    <p v-if="opened" role="status">{{ tr('远程仪表盘已在独立窗口打开。新连接会创建独立会话。', 'Remote dashboard opened in a separate window. Each new connection creates its own session.') }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p>{{ tr('复用现有仪表盘；支持 RTT、内存、SuperWatch、符号和 RTOS Trace。烧录和主机管理暂未开放；两端需新版服务。', 'Uses the existing dashboard for RTT, memory, SuperWatch, symbols and RTOS Trace. Flashing and host management are unavailable. Both ends require the updated service.') }}</p>
  </section>
</template>
<style scoped>
.remote-connect { display: grid; gap: 12px; }
form { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; }
label { display: grid; gap: 6px; flex: 1; min-width: 220px; }
input { padding: 8px; background: var(--bg); color: var(--fg); border: 1px solid var(--border); border-radius: var(--radius); }
p { color: var(--muted); }
[role=alert] { color: var(--danger); }
</style>
