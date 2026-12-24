<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { API_BASE } from '../lib/runtimeEndpoint'
import { tr } from '../composables/useLanguage'
import { transportLabel, type RelayHealth } from './config/relay'
import RelayHealthPanel from './config/RelayHealthPanel.vue'
const health = ref<RelayHealth>()
let generation = 0
const endpoint = ref('')
const peer = ref('')
const path = ref('')
const probe = ref('')
const state = ref<'checking' | 'connected' | 'ended' | 'disconnected'>('checking')
const props = defineProps<{ backendUnavailable?: boolean }>()
const emit = defineEmits<{ ended: []; paused: [value: boolean] }>()
let timer: ReturnType<typeof setInterval> | undefined
let refreshing = false
async function refresh() {
  if (refreshing || state.value === 'ended') return
  refreshing = true
  try {
    const response = await fetch(API_BASE, { cache: 'no-store', signal: AbortSignal.timeout(3000) })
    if (!response.ok) throw new Error('Unavailable')
    const value = await response.json()
    endpoint.value = /^ws:\/\/127\.0\.0\.1:/.test(value.endpoint) ? '' : value.endpoint
    peer.value = value.peer || ''
    path.value = transportLabel(value.transport)
    probe.value = value.identity.probe_id
    health.value = value.health
    emit('paused', value.connected !== true || !!value.health?.recovering)
    if (value.connected && value.health && !value.health.recovering && value.health.generation > generation) {
      generation = value.health.generation
      window.dispatchEvent(new Event('mklink:relay-restored'))
    }
    if (value.connected === false && value.ended === true) {
      state.value = 'ended'
      clearInterval(timer)
      emit('ended')
    } else {
      state.value = value.connected === true ? 'connected' : 'disconnected'
    }
  } catch { state.value = 'disconnected'; emit('paused', true) }
  finally { refreshing = false }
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
watch(() => props.backendUnavailable, offline => { if (offline) void refresh() })
onMounted(() => { void refresh(); timer = setInterval(refresh, 3000); window.addEventListener('pagehide', close) })
onUnmounted(() => { clearInterval(timer); window.removeEventListener('pagehide', close); close() })
</script>
<template>
  <div class="remote-session-bar" data-testid="remote-session-bar">
    <strong>{{ tr('远程设备', 'Remote device') }}</strong>
    <span>{{ [peer || endpoint, probe, path].filter(Boolean).join(' · ') }}</span>
    <RelayHealthPanel v-if="health && state !== 'ended'" compact :health="health" :ended="state === 'disconnected'" />
    <span v-if="health?.recovering">{{ tr('操作已暂停', 'Operations paused') }}</span>
    <span v-else-if="state === 'checking'" role="status">{{ tr('正在检查连接…', 'Checking connection…') }}</span>
    <span v-else-if="state === 'connected' && backendUnavailable" role="status">{{ tr('暂时无法更新仪表盘，正在重新检查…', 'Dashboard updates paused. Checking the connection…') }}</span>
    <span v-else-if="state === 'connected'" role="status">{{ tr('已连接', 'Connected') }}</span>
    <span v-else-if="state === 'ended'" role="status">{{ tr('协助已结束。', 'Session ended.') }}</span>
    <span v-else role="alert">{{ tr('连接已断开。请先核对未完成的操作，再重新连接。', 'Disconnected. Verify pending operations before reconnecting.') }}</span>
    <small v-if="state === 'ended'">{{ tr('仪表盘已停止更新。如有未完成的操作，请先核对结果。', 'Dashboard updates stopped. Check the outcome of pending operations.') }}</small>
    <small v-else>{{ tr('调试和烧录均操作此远端下载器。烧录前请核对芯片和固件。', 'Debugging and flashing use this remote probe. Check the chip and firmware before flashing.') }}</small>
    <button class="btn" @click="local">{{ tr('返回本地 / 更换设备', 'Local / Change device') }}</button>
  </div>
</template>
<style scoped>
.remote-session-bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding: 8px 20px; background: var(--surface); border-bottom: 2px solid var(--accent); }
span { overflow-wrap: anywhere; }
button { margin-left: auto; }
</style>
