<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { tr } from '../../composables/useLanguage'
import { API_BASE } from '../../lib/runtimeEndpoint'
import { relayRequest } from './relay'
import { openRemoteDashboard, type DashboardEndpoint } from './remoteDashboard'

const props = defineProps<{ sessionId: string }>()
const opening = ref(false)
const opened = ref(false)
const failed = ref(false)
let request: AbortController | undefined

async function open() {
  if (opening.value) return
  opened.value = failed.value = false
  opening.value = true
  const current = new AbortController()
  request = current
  const runtime = API_BASE
  const sessionId = props.sessionId
  const timeout = window.setTimeout(() => current.abort(), 30000)
  try {
    // Credentials belong to this local runtime only. Never put them in the
    // manual connection form, a window URL, the UI state or an error message.
    const { url, token, session_id } = await relayRequest<DashboardEndpoint & { session_id: string }>(
      'endpoint', current.signal, { session_id: sessionId },
    )
    current.signal.throwIfAborted()
    if (runtime !== API_BASE || session_id !== sessionId || session_id !== props.sessionId
        || typeof url !== 'string' || !/^ws:\/\/127\.0\.0\.1:[1-9]\d{0,4}\/?$/.test(url)
        || !new URL(url).port || typeof token !== 'string' || !token.length) throw new Error('invalid_state')
    await openRemoteDashboard({ url, token }, current.signal)
    opened.value = true
  } catch {
    failed.value = true
  } finally {
    window.clearTimeout(timeout)
    request = undefined
    opening.value = false
  }
}

onBeforeUnmount(() => request?.abort())
</script>

<template>
  <div class="dashboard-launch">
    <button class="btn btn-primary" data-testid="relay-dashboard" :disabled="opening" @click="open">
      {{ opening ? tr('正在连接下载器…', 'Connecting to the probe…') : tr('打开远程仪表盘', 'Open remote dashboard') }}
    </button>
    <p v-if="failed" role="alert">{{ tr('无法打开远程仪表盘，请核对现场连接和授权状态。', 'Could not open the remote dashboard. Check the site connection and approval.') }}</p>
    <p v-else-if="opened" role="status">{{ tr('仪表盘已在独立窗口打开。请保留此窗口，以便随时停止协助。', 'The dashboard opened in a separate window. Keep this window open to manage the session.') }}</p>
    <p v-else>{{ tr('仪表盘用于远端调试。通过本机 AI 调用烧录功能前，请核对目标和固件。', 'Use the dashboard for debugging. Verify the target and firmware before flashing through your local AI.') }}</p>
  </div>
</template>

<style scoped>
.dashboard-launch { display: grid; justify-items: start; gap: 8px; }
p { font-size: 13px; color: var(--muted); margin: 0; }
[role=alert] { color: var(--danger); }
</style>
