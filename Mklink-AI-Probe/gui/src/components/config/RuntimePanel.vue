<script setup lang="ts">
import { displayError, requestError } from '../../lib/requestError'
import { frontendFetch as fetch } from '../../lib/frontendControl'

import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { API_BASE, IS_REMOTE } from '../../lib/runtimeEndpoint'
import { tr } from '../../composables/useLanguage'
import { useMklinkApi } from '../../composables/useMklinkApi'
import ProbeSettingsPanel, { type ProbeSettings } from './ProbeSettingsPanel.vue'
import FactoryResetPanel from './FactoryResetPanel.vue'
import DiagnosticsExport from '../DiagnosticsExport.vue'

defineProps<{ openSessions?: boolean }>()

interface Client { id: string; name: string; kind: string; streams: string[]; expires_in: number | null }
interface Probe { probe_id: string; alias: string; port: string; identity_stable?: boolean; local_usb?: boolean }
interface Runtime {
  remote_controls?: boolean
  sleep_access_supported?: boolean; sleep_access_enabled?: boolean; sleep_access_atomic?: boolean
  device_generation?: number
  probe_settings?: ProbeSettings
  jobs?: { job_id: string; request_id: string; action: string; state: string; error: string | null }[]
  probe_id: string; status: string; connected: boolean; target_binding_lost?: boolean; busy: boolean; project_root: string
  probe: Probe | null
  probes?: Probe[]
  clients: Client[]; streams: { name: string; running: boolean; subscribers: number }[]
  operation: { path: string; client: string } | null
  last_operation: { path: string; http_status: number | null; duration_seconds: number } | null
}
const { bindProbe, refreshStatus: refreshDeviceStatus } = useMklinkApi()
const state = ref<Runtime | null>(null)
const statusFresh = ref(false)
const inLobby = computed(() => state.value?.status === 'unselected' && state.value.probe_id === 'lobby')
const candidates = computed(() => (state.value?.probes || []).filter(probe => probe.probe_id && probe.local_usb !== false))
const choice = ref('')
const selecting = ref(false)
const bindError = ref('')
watch([inLobby, candidates], () => {
  if (!inLobby.value || !candidates.value.some(probe => probe.probe_id === choice.value)) choice.value = ''
})
const error = ref('')
const acting = ref(false)
const stopped = ref(false)
const volume = ref('')
const probeAlias = ref('')
const aliasEdited = ref(false)
const aliasSaving = ref(false)
const aliasSaved = ref(false)
let timer: ReturnType<typeof setInterval> | undefined
let disposed = false
let refreshing: Promise<void> | undefined

function presenceLabel(status: string) {
  return ({ present: tr('设备在线', 'Present'), missing: tr('设备未连接', 'Missing'),
    port_changed: tr('端口已变化', 'Port changed'), unselected: tr('未选择设备', 'No probe selected') } as Record<string, string>)[status] || status
}

function jobLabel(state: string) {
  return ({ running: tr('执行中', 'Running'), succeeded: tr('成功', 'Succeeded'),
    failed: tr('失败', 'Failed'), unknown: tr('结果未知，请核对目标状态', 'Unknown: inspect target state') } as Record<string, string>)[state] || state
}

async function checkVolume() {
  acting.value = true
  volume.value = ''
  error.value = ''
  try {
    const response = await fetch(`${API_BASE}/api/runtime/control/volume`)
    const result = await response.json()
    if (!response.ok) throw new Error(requestError(result.detail, response.status, 'USB'))
    volume.value = `${result.drive} · ${tr('已核对 USB 身份', 'USB identity verified')}`
  } catch (e: any) { error.value = displayError(e) }
  finally { acting.value = false }
}

function refresh() {
  if (stopped.value) return Promise.resolve()
  if (!refreshing) refreshing = readStatus().finally(() => { refreshing = undefined })
  return refreshing
}

async function readStatus() {
  try {
    const response = await fetch(`${API_BASE}/api/runtime/control/status`)
    if (!response.ok) throw new Error(tr('读取后台状态失败', 'Could not read runtime status'))
    const value = await response.json()
    if (IS_REMOTE && value.remote_controls !== true) throw new Error(tr('请更新现场端后重新协助。', 'Update the site app and pair again.'))
    if (!disposed) {
      if (state.value?.probe_id !== value.probe_id || !aliasEdited.value) {
        probeAlias.value = value.probe?.alias || ''
        aliasEdited.value = false
      }
      state.value = value
      statusFresh.value = true
    }
  } catch (e: any) {
    if (!disposed) { statusFresh.value = false; error.value = displayError(e) }
  }
}

async function bindSelection() {
  const requested = choice.value
  if (!inLobby.value || !statusFresh.value || stopped.value || IS_REMOTE || selecting.value || state.value?.busy
    || !candidates.value.some(probe => probe.probe_id === requested)) return
  selecting.value = true
  bindError.value = ''
  try {
    const response = await bindProbe(requested)
    if (response.probe_id !== requested || !Number.isInteger(response.device_generation)) {
      throw new Error(tr('下载器身份未确认，请刷新后重新选择。', 'Could not confirm this probe. Refresh and select again.'))
    }
    if (refreshing) await refreshing
    await refresh()
  } catch (e) { if (!disposed) bindError.value = displayError(e) }
  finally { if (!disposed) selecting.value = false }
}

async function toggleSleepAccess() {
  const current = state.value
  if (!statusFresh.value || !current?.connected || !current.sleep_access_supported || current.device_generation === undefined || acting.value) return
  const enabled = !current.sleep_access_enabled
  acting.value = true
  error.value = ''
  try {
    const response = await fetch(`${API_BASE}/api/device/sleep-debug`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-MKLink-Probe': current.probe_id,
        'X-MKLink-Device-Generation': String(current.device_generation) },
      body: JSON.stringify({ enabled }),
    })
    const result = await response.json()
    if (!response.ok || result.enabled !== enabled) {
      throw new Error(result.detail ? requestError(result.detail, response.status, 'MKLink')
        : tr('请核对当前采集和睡眠访问状态', 'Check active captures and sleep access status'))
    }
    if (!disposed && result.firmware_warning) error.value = result.firmware_warning
  } catch (e: any) { if (!disposed) error.value = displayError(e) }
  finally {
    if (!disposed) { await refresh(); acting.value = false }
  }
}

async function saveProbeAlias() {
  if (aliasSaving.value || !state.value?.probe?.identity_stable) return
  aliasSaving.value = true
  aliasSaved.value = false
  error.value = ''
  try {
    const response = await fetch(`${API_BASE}/api/runtime/alias`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ probe: state.value.probe_id, alias: probeAlias.value }),
    })
    if (!response.ok) throw new Error(requestError((await response.json()).detail, response.status, 'MKLink'))
    aliasEdited.value = false
    aliasSaved.value = true
    await refresh()
  } catch (e: any) { if (!disposed) error.value = displayError(e) }
  finally { aliasSaving.value = false }
}

async function act(action: string, parameters: Record<string, string> = {}) {
  if (IS_REMOTE && (!statusFresh.value || action !== 'stop-acquisition')) return
  const prompts: Record<string, string> = {
    'detach-client': tr('结束此 AI/CLI/SDK 会话？采集和设备连接将保留。', 'End this AI/CLI/SDK session? Acquisition and device connection will remain.'),
    'stop-acquisition': tr('停止选定采集？有其他订阅者时会拒绝。', 'Stop this capture? Other subscribers will prevent it.'),
    'release-device': tr('停止此下载器的采集并断开所有目标会话？正在执行的硬件操作会先完成收尾。', 'Stop this probe’s captures and disconnect its target sessions? Admitted hardware operations finish first.'),
    'stop-backend': tr('退出此下载器后台？本窗口随后将离线。', 'Exit this probe backend? This window will go offline.'),
  }
  if (!window.confirm(prompts[action])) return
  acting.value = true
  error.value = ''
  try {
    const response = await fetch(`${API_BASE}/api/runtime/control/${action}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...parameters, confirm: true }),
    })
    const payload = await response.json()
    if (!response.ok) throw new Error(requestError(payload.detail, response.status, 'MKLink'))
    if (action === 'stop-backend') stopped.value = true
    else {
      if (action === 'release-device') await refreshDeviceStatus()
      await refresh()
    }
  } catch (e: any) { error.value = displayError(e) }
  finally { acting.value = false }
}

onMounted(() => { void refresh(); timer = setInterval(refresh, 2000) })
onUnmounted(() => { disposed = true; if (timer) clearInterval(timer) })
</script>

<template>
  <section v-if="inLobby && !stopped" class="card runtime-panel lobby-selection" data-testid="settings-lobby">
    <h2>{{ tr('下载器参数', 'Probe parameters') }}</h2>
    <div class="runtime-actions">
      <label>{{ tr('本地 USB 下载器', 'Local USB probe') }}
        <select v-model="choice" class="form-input" data-testid="lobby-probe" :disabled="!statusFresh || selecting || IS_REMOTE">
          <option value="">{{ tr('请选择下载器', 'Select a probe') }}</option>
          <option v-for="probe in candidates" :key="probe.probe_id" :value="probe.probe_id">{{ [probe.alias, probe.port, probe.probe_id].filter(Boolean).join(' · ') }}</option>
        </select>
      </label>
      <button type="button" class="btn btn-sm" data-testid="bind-probe" :disabled="!choice || !statusFresh || selecting || IS_REMOTE || state?.busy" @click="bindSelection">{{ tr('选择此下载器', 'Use this probe') }}</button>
    </div>
    <p v-if="!candidates.length" class="runtime-muted">{{ tr('未发现本地 USB 下载器。', 'No local USB probe found.') }}</p>
    <p v-if="bindError" role="alert" class="runtime-error">{{ bindError }}</p>
  </section>
  <ProbeSettingsPanel v-else :probe-id="state?.probe_id || ''" :generation="state?.device_generation"
    :present="!!(statusFresh && !stopped && state?.status === 'present' && state.probe && state.probe.local_usb !== false)"
    :connected="!!(state?.connected && !state.target_binding_lost)" :stable="state?.probe?.identity_stable"
    :busy="!!(acting || state?.busy || state?.streams?.some(stream => stream.running))"
    :field-controls="IS_REMOTE && state?.remote_controls === true && statusFresh"
    :alias="state?.probe?.alias" :port="state?.probe?.port" :remote="IS_REMOTE" :settings="state?.probe_settings" />
  <section class="card runtime-panel" data-testid="runtime-panel">

    <p v-if="error" role="alert" class="runtime-error">{{ error }}</p>
    <p v-if="stopped" role="status">{{ tr('后台已退出。重新打开设备窗口可再次启动。', 'Backend exited. Open a device window to start it again.') }}</p>
    <details :open="IS_REMOTE" data-testid="runtime-environment">
      <summary>{{ tr('运行环境', 'Runtime environment') }}</summary>
      <div class="group-body">
        <button class="btn btn-sm" @click="refresh">{{ tr('刷新状态', 'Refresh status') }}</button>
        <template v-if="state && !stopped">
          <dl class="runtime-details">
            <dt>{{ tr('下载器', 'Probe') }}</dt><dd>{{ state.probe?.alias || state.probe_id }} <span v-if="state.probe">· {{ state.probe.port }}</span></dd>
            <dt>{{ tr('连接状态', 'Connection') }}</dt><dd data-testid="runtime-presence">{{ presenceLabel(state.status) }} · {{ state.connected ? tr('已连接', 'Connected') : tr('已释放', 'Released') }}</dd>
            <template v-if="!IS_REMOTE"><dt>{{ tr('工程', 'Project') }}</dt><dd>{{ state.project_root }}</dd></template>
            <dt v-if="IS_REMOTE">{{ tr('后台状态', 'Backend') }}</dt><dd v-if="IS_REMOTE">{{ state.busy ? tr('忙碌', 'Busy') : tr('空闲', 'Idle') }}</dd>
            <dt v-else>{{ tr('当前操作', 'Current operation') }}</dt><dd v-if="!IS_REMOTE" data-testid="runtime-operation">{{ state.operation ? `${state.operation.client} · ${state.operation.path}` : tr('空闲', 'Idle') }}</dd>
          </dl>
          <p v-if="(state.status === 'missing' || state.status === 'port_changed')" class="runtime-error">{{ tr('原设备未就绪。请结束旧会话、停止采集并释放连接，然后按原设备身份重新连接。不会自动选择其他下载器。', 'Bound probe is not ready. End old sessions, stop capture, release the connection, then reconnect the same identity.') }}</p>
          <div v-if="!IS_REMOTE && state.probe?.identity_stable" class="runtime-alias">
            <label for="probe-alias">{{ tr('本机别名', 'Local alias') }}</label>
            <input id="probe-alias" v-model="probeAlias" class="form-input" data-testid="probe-alias" maxlength="64" :disabled="aliasSaving" @input="aliasEdited = true; aliasSaved = false" />
            <button class="btn btn-sm" data-testid="save-probe-alias" :disabled="aliasSaving || !aliasEdited" @click="saveProbeAlias">{{ tr('保存别名', 'Save alias') }}</button>
            <span v-if="aliasSaved" role="status">{{ tr('别名已保存', 'Alias saved') }}</span>
            <p class="runtime-muted">{{ tr('别名仅保存在本机，用于区分下载器，不修改下载器固件。', 'Aliases identify probes on this computer only; probe firmware is unchanged.') }}</p>
          </div>
          <div v-if="state.connected && state.status === 'present' && state.sleep_access_supported" class="runtime-row">
            <div><strong>{{ tr('睡眠访问', 'Sleep access') }}</strong>
              <p class="runtime-muted">{{ state.sleep_access_atomic
                ? tr('内存访问后恢复原运行状态。关闭睡眠访问后可启动 RTT、SuperWatch 或 SystemView。', 'Memory access restores the previous core state. Turn off sleep access to start RTT, SuperWatch or SystemView.')
                : tr('用于周期唤醒的 Cortex-M 内存访问，可能短暂停核。开启前请停止实时采集。', 'For memory access on periodically waking Cortex-M targets. The core may halt briefly. Stop live captures before enabling.') }}</p>
            </div>
            <button class="btn btn-sm" data-testid="sleep-access" :aria-pressed="!!state.sleep_access_enabled"
              :disabled="!statusFresh || acting || state.busy || state.device_generation === undefined" @click="toggleSleepAccess">{{ state.sleep_access_enabled
                ? tr('关闭睡眠访问', 'Turn off sleep access') : tr('开启睡眠访问', 'Enable sleep access') }}</button>
          </div>
          <div v-if="!IS_REMOTE" class="runtime-actions">
            <button v-if="state.status === 'present'" class="btn" :disabled="acting" @click="checkVolume">{{ tr('核对下载器磁盘', 'Check probe volume') }}</button><span>{{ volume }}</span>
            <button v-if="state.probe_id !== 'lobby'" class="btn" :disabled="acting" data-testid="runtime-release" @click="act('release-device')">{{ tr('释放下载器', 'Release probe') }}</button>
            <button class="btn" :disabled="acting || state.busy" @click="act('stop-backend')">{{ tr('退出后台', 'Exit backend') }}</button>
          </div>
        </template>
      </div>
    </details>
    <details v-if="state && !stopped" :open="openSessions" data-testid="runtime-sessions">
      <summary>{{ tr('会话与采集', 'Sessions and captures') }}</summary>
      <div class="group-body">
        <h3>{{ tr('客户端', 'Clients') }} · {{ state.clients.length }}</h3>
        <p v-if="!state.clients.length">{{ tr('暂无客户端', 'No clients') }}</p>
        <div v-for="client in state.clients" :key="client.id" class="runtime-row" data-testid="runtime-client">
          <div><strong>{{ client.name }}</strong> <span class="runtime-muted">{{ client.kind }} · {{ client.id.slice(0, 8) }}</span><p>{{ client.streams.join(', ') || tr('无采集订阅', 'No capture subscriptions') }}</p></div>
          <button v-if="!IS_REMOTE && client.kind !== 'gui'" class="btn btn-sm" :disabled="acting || state.busy" @click="act('detach-client', { client_id: client.id })">{{ tr('结束会话', 'End session') }}</button>
          <span v-else-if="!IS_REMOTE" class="runtime-muted">{{ tr('关闭对应的桌面窗口或浏览器标签页即可结束此会话。', 'Close the corresponding desktop window or browser tab to end this session.') }}</span>
        </div>
        <h3>{{ tr('运行中的采集', 'Active captures') }}</h3>
        <p v-if="!state.streams.some(s => s.running)">{{ tr('暂无采集', 'No active capture') }}</p>
        <div v-for="stream in state.streams.filter(s => s.running)" :key="stream.name" class="runtime-row">
          <span>{{ stream.name }} · {{ stream.subscribers }} {{ tr('个 AI/CLI/SDK 订阅', 'AI/CLI/SDK subscribers') }}</span>
          <button v-if="['rtt', 'superwatch', 'systemview', 'vofa', 'serial', 'modbus'].includes(stream.name)" class="btn btn-sm" :disabled="!statusFresh || acting || (state.busy && !['serial', 'modbus'].includes(stream.name)) || stream.subscribers > 0" @click="act('stop-acquisition', { stream: stream.name })">{{ tr('停止采集', 'Stop capture') }}</button>
        </div>
      </div>
    </details>
    <FactoryResetPanel v-if="!IS_REMOTE && !inLobby && state?.probe?.local_usb && state.probe.identity_stable && !stopped"
      :key="state.probe_id" :probe-id="state.probe_id" :generation="state.device_generation"
      :present="statusFresh && state.status === 'present'"
      :busy="!!(acting || state.busy || state.streams.some(s => s.running))" />
    <details data-testid="runtime-diagnostics">
      <summary>{{ tr('诊断与任务记录', 'Diagnostics and jobs') }}</summary>
      <div class="group-body">
        <DiagnosticsExport v-if="!IS_REMOTE" />
        <p v-if="IS_REMOTE && !state?.jobs?.length" class="runtime-muted">{{ tr('暂无现场任务记录', 'No site jobs') }}</p>
        <template v-if="state?.jobs?.length">
          <h3>{{ tr('最近独占任务', 'Recent exclusive jobs') }}</h3>
          <div v-for="job in state.jobs.slice(0, 8)" :key="job.job_id" class="runtime-row" data-testid="runtime-job">
            <div><strong>{{ job.action }} · {{ jobLabel(job.state) }}</strong><p>{{ job.job_id }}</p><p v-if="job.error">{{ displayError(job.error) }}</p></div>
          </div>
          <p class="runtime-muted">{{ tr('关闭客户端不会取消任务。结果未知时请先核对目标，不要重新提交。后台最多保留 64 个任务。', 'Closing a client does not cancel its job. Inspect the target before submitting again after an unknown result. Up to 64 jobs are retained.') }}</p>
        </template>
      </div>
    </details>
  </section>
</template>

<style scoped>
.lobby-selection { margin-bottom: 16px; }
.lobby-selection label { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.runtime-alias { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.runtime-alias input { flex: 1; min-width: 120px; }
.runtime-alias p { flex-basis: 100%; }
.runtime-panel:not(.lobby-selection) { gap: 0; padding-block: 0; }
.runtime-panel details + details { border-top: 1px solid var(--border); }
.runtime-panel summary { padding: 14px 0; font-weight: 600; cursor: pointer; }
.group-body { display: grid; gap: 12px; padding: 0 0 16px; }
.group-body > button { justify-self: start; }
.runtime-panel { display: flex; flex-direction: column; gap: 16px; }
.runtime-row, .runtime-actions { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
h2, h3, p { margin: 0; }
.runtime-row p { margin-top: 6px; }
.runtime-muted { color: var(--muted); font-size: 12px; }
.runtime-details { display: grid; grid-template-columns: 100px 1fr; gap: 10px; margin: 0; }
.runtime-details dt { color: var(--muted); }
.runtime-details dd { margin: 0; overflow-wrap: anywhere; }
.runtime-row { border: 1px solid var(--border); border-radius: var(--radius); padding: 12px; }
.runtime-actions { justify-content: flex-start; flex-wrap: wrap; }
.runtime-error { color: var(--accent); overflow-wrap: anywhere; }
@media (max-width: 680px) {
  .runtime-row { flex-wrap: wrap; }
  .runtime-details { grid-template-columns: auto minmax(0, 1fr); }
  .lobby-selection label, .lobby-selection select { max-width: 100%; }
}
</style>
