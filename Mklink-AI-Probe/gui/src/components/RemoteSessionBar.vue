<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { API_BASE } from '../lib/runtimeEndpoint'
import { tr } from '../composables/useLanguage'
import { transportLabel } from './config/relay'
const endpoint = ref('')
const peer = ref('')
const path = ref('')
const probe = ref('')
const connected = ref(false)
let timer: ReturnType<typeof setInterval> | undefined
async function refresh() {
  try {
    const response = await fetch(API_BASE)
    if (!response.ok) throw new Error('Unavailable')
    const value = await response.json()
    endpoint.value = /^ws:\/\/127\.0\.0\.1:/.test(value.endpoint) ? '' : value.endpoint
    peer.value = value.peer || ''
    path.value = transportLabel(value.transport)
    probe.value = value.identity.probe_id
    connected.value = value.connected
  } catch { connected.value = false }
}
function close() {
  void fetch(`${API_BASE}/close`, { method: 'POST', keepalive: true }).catch(() => {})
}
function local() {
  const url = new URL(window.location.href)
  url.searchParams.delete('remote')
  url.hash = '/remote-service'
  window.location.assign(url.toString())
}
onMounted(() => { void refresh(); timer = setInterval(refresh, 3000); window.addEventListener('pagehide', close) })
onUnmounted(() => { clearInterval(timer); window.removeEventListener('pagehide', close); close() })
</script>
<template>
  <div class="remote-session-bar" data-testid="remote-session-bar">
    <strong>{{ tr('远程设备', 'Remote device') }}</strong>
    <span>{{ [peer || endpoint, probe, path].filter(Boolean).join(' · ') }}</span>
    <span>{{ connected ? tr('已连接', 'Connected') : tr('连接已断开。请先核对未完成的操作，再重新连接。', 'Disconnected. Verify pending operations before reconnecting.') }}</span>
    <small>{{ tr('此窗口仅操作远端下载器。仪表盘不提供烧录入口。', 'This dashboard controls the remote probe only. Flashing is unavailable in this window.') }}</small>
    <button class="btn" @click="local">{{ tr('返回本地 / 更换设备', 'Local / Change device') }}</button>
  </div>
</template>
<style scoped>
.remote-session-bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding: 8px 20px; background: var(--surface); border-bottom: 2px solid var(--accent); }
span { overflow-wrap: anywhere; }
button { margin-left: auto; }
</style>
