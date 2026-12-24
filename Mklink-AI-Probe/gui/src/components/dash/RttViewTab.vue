<template>
  <div class="rtt-view-tab" @dblclick="fitPanels">
    <SetupHint
      v-if="!deviceConnected"
      kind="device"
      :message="tr('RTT 实时采集需要连接 MKLink 设备。', 'Live RTT capture requires an MKLink device connection.')"
      :primary-label="tr('连接设备', 'Connect Device')"
      :busy="connecting || loadingSymbols"
      @primary="quickConnect"
    />
      <div class="rtt-config-row">
        <SymbolFileButton class="btn-search" data-testid="rtt-open-symbol" :busy="reloadingSources" />
        <label :for="guiId('rtt-address')">{{ tr('RTT 地址', 'RTT Address') }}</label>
        <input
          :id="guiId('rtt-address')" v-model="rttAddress" class="rtt-address" data-testid="rtt-address"
          type="text" spellcheck="false" placeholder="0x20000000" @input="onAddressInput"
        >
        <button data-testid="rtt-search" type="button" class="btn-search" :title="addressSource" @click="searchRttAddress">
          <Search :size="15" />
          <span>{{ searching ? tr('搜索中', 'Searching') : tr('自动搜索', 'Auto Search') }}</span>
        </button>
        <button v-if="sourcePending" data-testid="reload-sources" type="button" class="btn-search"
          :disabled="reloadingSources" :title="tr('核对下次启动的 RTT 地址，当前采集继续使用原地址', 'Check the next RTT start address. The active capture keeps its current address.')"
          @click="reloadSources">{{ tr('核对 RTT 地址', 'Check RTT address') }}</button>
        <div class="rtt-channel-options" :aria-label="tr('显示通道', 'Visible channels')">
          <label v-for="ch in availableChannels" :key="ch.channel" :title="ch.name || `RTT ${ch.channel}`">
            <input type="checkbox" :data-testid="`rtt-channel-${ch.channel}`"
              :checked="!hiddenChannels.has(ch.channel)" @change="toggleChannel(ch.channel)">
            CH {{ ch.channel }}
          </label>
        </div>
        <ControlToolbar
          :state="toolbarState"
          :device-connected="deviceConnected && !searching && !loadingSymbols"
          @start="onStart" @stop="onStop" :hide-pause="true"
        />
      </div>
      <div v-if="visibleError" class="rtt-error" role="alert">{{ displayError(visibleError) }}</div>
      <div ref="channelGrid" class="rtt-channel-grid" :class="{ 'auto-fit': autoFit, multiple: activeChannels.filter(ch => !hiddenChannels.has(ch)).length > 1 }">
        <RttChannelPanel v-for="ch in activeChannels" :key="ch" :ref="el => setChannelSurface(ch, el)" :channel="ch" :panel-id="panelId ? `${panelId}-rtt-${ch}` : undefined"
          v-show="!hiddenChannels.has(ch)"
          :running="active !== false && !hiddenChannels.has(ch) && statusRunning && !runtimeError" :session="captureSession" :channel-status="channelStatus[String(ch)]"
          :send-enabled="!stopping && !runtimeError && downBuffers.some(b => b.channel === ch && b.active)" />
      </div>
  </div>
</template>

<script setup lang="ts">
import { applyRebuiltRtt } from '../../lib/activeSymbolSource'
import { displayError, requestError } from '../../lib/requestError'
import { frontendFetch as fetch } from '../../lib/frontendControl'

import type { SemanticExecutionContext } from '../../lib/frontendControl'

import type { SemanticSurface, JsonObject } from '../../lib/frontendControl'
import { useGuiId } from '../../lib/guiAutomation'
const guiId = useGuiId()
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { trackedSymbolPending, reloadTrackedSymbolSource } from '../../lib/trackedSymbolSource'
import { Search } from '@lucide/vue'
import SymbolFileButton from './SymbolFileButton.vue'
import { CAPTURE_START_TIMEOUT_MS } from '../../lib/captureStartup'
import { useDashboard } from '../../composables/useDashboard'
import { useMklinkApi } from '../../composables/useMklinkApi'
import { useDashboardSetup } from '../../composables/useDashboardSetup'
import { DESKTOP_SETTINGS_CHANGED_EVENT, isSameFileSourcePath, loadDesktopSettings, saveDesktopSettings, type DesktopSettings } from '../../lib/desktopSettings'
import { cancelRttAddressRefresh } from '../../lib/rttSymbolAddress'
import ControlToolbar from './ControlToolbar.vue'
import SetupHint from './SetupHint.vue'
import RttChannelPanel from './RttChannelPanel.vue'
import { tr } from '../../composables/useLanguage'
import { API_BASE } from '../../lib/runtimeEndpoint'
import type { DeviceStatus } from '../../types/mklink'
import { useToast } from '../../composables/useToast'
const props = withDefaults(defineProps<{ deviceConnected: boolean; panelId?: string; active?: boolean }>(), { active: true })
const channelSurfaces = new Map<number, SemanticSurface>()
let restoredChannels: JsonObject = {}
function setChannelSurface(channel: number, surface: unknown) {
  if (!surface) { channelSurfaces.delete(channel); return }
  if (channelSurfaces.get(channel) === surface) return
  channelSurfaces.set(channel, surface as SemanticSurface)
  if (restoredChannels[channel]) (surface as SemanticSurface).restore?.(restoredChannels[channel])
}
defineExpose({
  catalog: () => [...channelSurfaces].flatMap(([channel, surface]) => surface.catalog().map(action => ({ ...action, name: `channel.${channel}.${action.name}` }))),
  read: () => ({ running: statusRunning.value, error: runtimeError.value || actionError.value, view: {
    hidden: [...hiddenChannels.value], channels: Object.fromEntries([...channelSurfaces].map(([channel, surface]) => [channel, surface.read().view])),
  }, channels: Object.fromEntries([...channelSurfaces].map(([channel, surface]) => [channel, surface.read()])) }),
  execute: (name: string, args: JsonObject, context?: SemanticExecutionContext) => {
    const match = /^channel\.(\d+)\.(.+)$/.exec(name)
    const surface = match && channelSurfaces.get(Number(match[1]))
    if (!surface) throw new Error('RTT channel is not available')
    return surface.execute(match![2]!, args, context)
  },
  restore: (view: JsonObject) => {
    if (Array.isArray(view.hidden)) hiddenChannels.value = new Set(view.hidden.filter((channel: unknown) => Number.isInteger(channel) && Number(channel) >= 0 && Number(channel) < 256))
    restoredChannels = view.channels && typeof view.channels === 'object' ? view.channels : {}
    for (const [channel, surface] of channelSurfaces) if (restoredChannels[channel]) surface.restore?.(restoredChannels[channel])
  },
})
const dash = useDashboard('rtt')
const toast = useToast()
const { findRtt, deviceStatus } = useMklinkApi()
const {
  connecting,
  loadingSymbols,
  quickConnect,
} = useDashboardSetup()
const desktopStorage = localStorage
const settings = ref<DesktopSettings>(loadDesktopSettings(desktopStorage))
const rttAddress = ref(settings.value.rttAddress)
const addressError = ref('')
const addressSource = ref('')
const searching = ref(false)
const starting = ref(false)
const stopping = ref(false)
const statusRunning = ref(false)
const backendSourcePending = ref(false)
const checkedSource = ref('')
const sourceSequence = ref(0)
const pendingKey = computed(() => `${sourceSequence.value}:${trackedSymbolPending.value}`)
const sourcePending = computed(() => (backendSourcePending.value || trackedSymbolPending.value > 0) && checkedSource.value !== pendingKey.value)
const reloadingSources = ref(false)
const statusKnown = ref(false)
const downBuffers = ref<Array<{ channel?: number, active?: boolean }>>([])
const runtimeError = ref<string | null>(null)
const actionError = ref<string | null>(null)
const activeChannels = ref<number[]>([0])
const hiddenChannels = ref(new Set<number>(settings.value.rttHiddenChannels || []))
const upBuffers = ref<Array<{ channel: number, name?: string, active?: boolean }>>([])
const channelGrid = ref<HTMLElement | null>(null)
const autoFit = ref(false)
const inspectedChannels = ref<{ address: string, channels: number[], up_buffers: typeof upBuffers.value } | null>(null)
function fitPanels(event: MouseEvent): void {
  const target = event.target
  if (!(target instanceof HTMLElement) || !target.matches(
    '.rtt-view-tab, .rtt-channel-grid, .rtt-channel-panel, .rtt-channel-panel header, .channel-content, .rtt-view-toolbar, .rtt-primary-tools, .resize-hint',
  )) return
  channelGrid.value?.querySelectorAll<HTMLElement>('.rtt-channel-panel').forEach(panel => {
    panel.style.removeProperty('width')
    panel.style.removeProperty('height')
  })
  autoFit.value = true
}
watch(() => props.deviceConnected, () => {
  searchGeneration++
  searching.value = false
  inspectedChannels.value = null
})
const availableChannels = computed(() => activeChannels.value.map(channel => ({
  channel, name: upBuffers.value.find(item => item.channel === channel)?.name,
})))
function toggleChannel(channel: number): void {
  const next = new Set(hiddenChannels.value)
  if (next.has(channel)) next.delete(channel)
  else next.add(channel)
  hiddenChannels.value = next
  persistSettings({ ...loadDesktopSettings(desktopStorage), rttHiddenChannels: [...next] })
}
const captureSession = ref<string>()
const channelStatus = ref<Record<string, { numeric_channels?: string[], encoding?: string }>>({})
// Zero lets the host bound the default scan to the actual RAM map.
const RTT_SEARCH_SIZE = 0
const effectiveRunning = computed(() => (
  statusKnown.value ? statusRunning.value : dash.state.value === 'running'
))
// Discovery and start can report the same failure. Keep one message outside the
// row so the error can wrap without narrowing the address or moving the controls.
const visibleError = computed(() => actionError.value || addressError.value || runtimeError.value || dash.error.value)
const toolbarState = computed(() => (
  runtimeError.value ? 'error' :
    starting.value ? 'starting' :
        effectiveRunning.value ? 'running' :
          statusKnown.value ? 'idle' : dash.state.value
))
let statusTimer: ReturnType<typeof setTimeout> | null = null
let disposed = false
let searchGeneration = 0
let statusEpoch = 0
function persistSettings(next: DesktopSettings): void {
  settings.value = saveDesktopSettings(desktopStorage, next)
}

function syncRttAddressFromSettings(): void {
  const latest = loadDesktopSettings(desktopStorage)
  const sourceChanged = !sameRttSearchSource(settings.value.symbolPath, latest.symbolPath)
  const addressChanged = latest.rttAddress !== rttAddress.value
  if (sourceChanged || addressChanged) {
    addressError.value = ''
    addressSource.value = ''
    statusEpoch++
    inspectedChannels.value = null
    searchGeneration++
    searching.value = false
  }
  settings.value = latest
  hiddenChannels.value = new Set(latest.rttHiddenChannels || [])
  if (addressChanged) {
    rttAddress.value = latest.rttAddress
  }
}

function sameRttSearchSource(left: string | undefined, right: string | undefined): boolean {
  const leftPath = left?.trim() || ''
  const rightPath = right?.trim() || ''
  if (!leftPath || !rightPath) return leftPath === rightPath
  return isSameFileSourcePath(leftPath, rightPath)
}

function currentSearchPath(settings: DesktopSettings): string {
  const active = deviceStatus.value.axf
  return (active?.loaded && active.axf_path ? active.axf_path : settings.symbolPath).trim()
}

function isRttAddress(value: string): boolean {
  return /^0x[0-9a-f]{1,8}$/i.test(value)
}

function onAddressInput(): void {
  inspectedChannels.value = null
  cancelRttAddressRefresh(desktopStorage)
  searchGeneration++
  searching.value = false
  addressError.value = ''
  addressSource.value = ''
  const address = rttAddress.value.trim()
  if (isRttAddress(address)) {
    persistSettings({ ...settings.value, rttAddress: address })
  }
}

async function searchRttAddress(): Promise<void> {
  cancelRttAddressRefresh(desktopStorage)
  const generation = ++searchGeneration
  searching.value = true
  addressError.value = ''
  const initialSettings = loadDesktopSettings(desktopStorage)
  settings.value = initialSettings
  const initialAddress = initialSettings.rttAddress
  const symbolPath = currentSearchPath(initialSettings)
  const source = symbolPath || undefined
  try {
    const result = await findRtt(source)
    if (disposed || generation !== searchGeneration) return
    const latest = loadDesktopSettings(desktopStorage)
    if (
      !sameRttSearchSource(symbolPath, currentSearchPath(latest))
      || latest.rttAddress !== initialAddress
    ) return
    if (!result.addr || !isRttAddress(result.addr)) {
      throw new Error(result.details?.join(tr('；', '; ')) || result.warnings?.join(tr('；', '; ')) || tr('未找到 RTT 地址', 'RTT address not found'))
    }
    rttAddress.value = result.addr
    addressSource.value = result.source || (source ? tr('所选文件', 'Selected file') : tr('工程自动检测', 'Project auto-detection'))
    persistSettings({ ...latest, rttAddress: result.addr })
    inspectedChannels.value = null
    if (props.deviceConnected) {
      const deviceResponse = await fetch(`${API_BASE}/api/device/status`)
      if (!deviceResponse.ok) throw new Error(tr('读取设备状态失败', 'Could not read device status'))
      const device: DeviceStatus = await deviceResponse.json()
      if (disposed || generation !== searchGeneration) return
      if (device.connected && (Number(device.idcode) > 0 || device.target_attach?.profile)) {
        const headers: Record<string, string> = { 'Content-Type': 'application/json' }
        if (device.probe_id) headers['X-MKLink-Probe'] = device.probe_id
        if (device.device_generation !== undefined) headers['X-MKLink-Device-Generation'] = String(device.device_generation)
        const response = await fetch(`${API_BASE}/api/device/rtt-control-block`, {
          method: 'POST', headers,
          body: JSON.stringify({ address: result.addr }),
        })
        const info = await response.json()
        if (disposed || generation !== searchGeneration) return
        if (!response.ok) throw new Error(requestError(info.detail, response.status, 'RTT'))
        inspectedChannels.value = { address: result.addr, channels: info.channels, up_buffers: info.up_buffers }
        if (!statusRunning.value) {
          activeChannels.value = info.channels
          upBuffers.value = info.up_buffers
        }
      }
    }
  } catch (caught) {
    if (!disposed && generation === searchGeneration) {
      addressError.value = caught instanceof Error ? caught.message : String(caught)
    }
  } finally {
    if (!disposed && generation === searchGeneration) searching.value = false
  }
}

let lastSourceChange = 0
async function reloadSources(): Promise<void> {
  reloadingSources.value = true
  const generation = searchGeneration
  try {
    const key = pendingKey.value
    let result = await reloadTrackedSymbolSource(undefined, 'rtt')
    if (!result) {
      const response = await fetch(`${API_BASE}/api/symbols/reload-sources?scope=rtt`, { method: 'POST' })
      const body = await response.json()
      if (!response.ok) throw new Error(requestError(body.detail, response.status, 'RTT'))
      result = body
    }
    if (disposed || generation !== searchGeneration) return
    if (!result || !result.rtt_addr || !isRttAddress(result.rtt_addr)) throw new Error(tr('文件中未找到 RTT 控制块', 'No RTT control block found in file'))
    rttAddress.value = result.rtt_addr
    persistSettings({ ...settings.value, rttAddress: result.rtt_addr })
    checkedSource.value = key
    toast.success(result.address_changed ? tr('地址已更新，下次启动 RTT 时使用', 'Address updated for the next RTT start') : tr('RTT 地址已核对', 'RTT address checked'), 2500)
  } catch (error) {
    toast.error(error instanceof Error ? error.message : String(error))
  } finally {
    reloadingSources.value = false
  }
}
async function refreshStatus(): Promise<Record<string, any> | null> {
  const epoch = statusEpoch
  try {
    const response = await fetch(`${API_BASE}/api/dash/rtt/status`)
    if (response.ok) {
      const status = await response.json()
      if (disposed || epoch !== statusEpoch) return null
      const event = status.file_source_change
      const changed = event?.axf_path && !sameRttSearchSource(event.axf_path, settings.value.symbolPath)
        ? null : event
      sourceSequence.value = changed?.sequence ?? 0
      backendSourcePending.value = changed?.state === 'awaiting-reload' || changed?.state === 'failed'
      if (changed && changed.sequence !== lastSourceChange) {
        lastSourceChange = changed.sequence
        if (changed.error) toast.error(changed.error)
        if (changed.automatic && changed.state === 'applied') {
          applyRebuiltRtt(changed)
        } else if (!changed.pending && changed.state === 'applied') {
          rttAddress.value = changed.rtt_addr && isRttAddress(changed.rtt_addr) ? changed.rtt_addr : ''
          persistSettings({ ...settings.value, rttAddress: rttAddress.value })
        }
      }
      statusKnown.value = true
      statusRunning.value = status.running === true
      const newSession = status.session && status.session !== captureSession.value
      captureSession.value = status.session
      channelStatus.value = status.channel_status || {}
      const preview = !status.running && inspectedChannels.value?.address === rttAddress.value ? inspectedChannels.value : null
      activeChannels.value = preview ? preview.channels : Array.isArray(status.channels) && status.channels.length ? status.channels : [0]
      upBuffers.value = preview ? preview.up_buffers : Array.isArray(status.up_buffers) ? status.up_buffers : []
      downBuffers.value = Array.isArray(status.down_buffers) ? status.down_buffers : []
      if (typeof status.error === 'string' && status.error) runtimeError.value = status.error
      else if (newSession) {
        runtimeError.value = null
        addressError.value = ''
      }
      return status
    }
  } catch { /* low-rate status retries below */ }
  return null
}

async function pollStatus(): Promise<void> {
  await refreshStatus()
  if (!disposed) statusTimer = setTimeout(pollStatus, 1_000)
}

async function waitForRttReady(timeoutMs = CAPTURE_START_TIMEOUT_MS): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  while (!disposed && Date.now() < deadline) {
    const status = await refreshStatus()
    if (runtimeError.value) return false
    if (status?.running === true && typeof status.control_block_addr === 'string') {
      return true
    }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!disposed) {
    runtimeError.value = tr('RTT 后台准备超时；请查看后台错误和连接状态，地址不一定有误', 'RTT backend preparation timed out. Check backend errors and connection status; the address may be valid.')
    const stopped = await stopTimedOutRtt()
    statusRunning.value = false
    downBuffers.value = []
    if (!stopped) {
      runtimeError.value = tr('RTT 启动超时，后台仍在停止，请点击停止重试', 'RTT startup timed out while the backend is still stopping. Click Stop and retry.')
    }
  }
  return false
}

async function stopTimedOutRtt(maxAttempts = 3): Promise<boolean> {
  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    if (await dash.stop()) return true
    if (attempt + 1 < maxAttempts) {
      await new Promise(resolve => setTimeout(resolve, 500))
    }
  }
  return false
}

async function onStart(): Promise<void> {
  if (searching.value || starting.value || loadingSymbols.value) return
  addressError.value = ''
  actionError.value = null
  if (!props.deviceConnected) {
    runtimeError.value = tr('请先连接 MKLink 设备', 'Connect the MKLink device first')
    return
  }
  const address = rttAddress.value.trim()
  if (!isRttAddress(address)) {
    addressError.value = tr('请输入有效的 RTT 地址，例如 0x20001A40', 'Enter a valid RTT address, for example 0x20001A40')
    return
  }
  persistSettings({ ...settings.value, rttAddress: address })
  starting.value = true
  statusEpoch++
  try {
    stopping.value = false
    runtimeError.value = null
    const started = await dash.start({
      all_channels: true,
      addr: address,
      mode: 0,
      search_size: RTT_SEARCH_SIZE,
      encoding: settings.value.rttEncoding,
    })
    if (!started || disposed) return
    await waitForRttReady()
  } finally {
    starting.value = false
  }
}

async function onStop(): Promise<void> {
  if (stopping.value) return
  stopping.value = true
  actionError.value = null
  try {
    const stopped = await dash.stop()
    if (stopped) {
      statusEpoch++
      addressError.value = ''
      statusRunning.value = false
      downBuffers.value = []
      runtimeError.value = null
    } else {
      // A shared subscriber can refuse stop while the producer remains healthy.
      // Preserve this window's stream and render state until stop is accepted.
      actionError.value = dash.error.value || tr('RTT 停止未完成，请再次停止', 'RTT did not stop completely. Stop it again.')
    }
  } finally {
    stopping.value = false
  }
}

onMounted(() => {
  window.addEventListener(DESKTOP_SETTINGS_CHANGED_EVENT, syncRttAddressFromSettings)
  void pollStatus()
})
onUnmounted(() => {
  disposed = true
  searchGeneration++
  if (statusTimer !== null) clearTimeout(statusTimer)
  window.removeEventListener(DESKTOP_SETTINGS_CHANGED_EVENT, syncRttAddressFromSettings)
})
</script>

<style scoped>
.rtt-channel-grid { display: flex; flex-wrap: wrap; align-content: start; align-items: flex-start; gap: 12px; flex: 1; min-height: 0; overflow: auto; padding-top: 8px; }
.rtt-channel-grid.multiple > :deep(.rtt-channel-panel) { width: calc(50% - 6px); }
.rtt-channel-grid.auto-fit { display: grid; grid-template-columns: minmax(0, 1fr); grid-auto-rows: minmax(320px, 1fr); align-content: stretch; align-items: stretch; }
.rtt-channel-grid.auto-fit.multiple { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.rtt-channel-grid.auto-fit > :deep(.rtt-channel-panel) { width: 100%; height: 100%; }
@media (max-width: 1000px) { .rtt-channel-grid.auto-fit.multiple { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 1000px) { .rtt-channel-grid.multiple > :deep(.rtt-channel-panel) { width: 100%; } }
.rtt-view-tab { display: flex; flex-direction: column; height: 100%; min-height: 0; overflow: hidden; }
.rtt-config-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; min-height: 38px; flex-shrink: 0; padding: 2px 0 7px; border-bottom: 1px solid var(--border-subtle); overflow-x: auto; }
.rtt-config-row label { font-size: 12px; color: var(--muted); white-space: nowrap; }
.rtt-address { width: 136px; min-width: 110px; height: 30px; padding: 0 8px; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); color: inherit; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.rtt-channel-options { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.rtt-channel-options label { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
.rtt-channel-options input { accent-color: var(--accent); }
.rtt-config-row :deep(.control-toolbar) { padding: 0; flex-shrink: 0; margin-left: auto; }
.btn-search { height: 30px; display: inline-flex; align-items: center; gap: 5px; padding: 0 9px; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); color: inherit; cursor: pointer; }
.rtt-error { flex: none; min-width: 0; max-height: 6em; overflow: auto; margin-top: 6px; padding: 4px 8px; border-left: 3px solid var(--danger, #dc2626); color: var(--danger, #dc2626); font-size: 12px; line-height: 1.5; white-space: normal; overflow-wrap: anywhere; }
.btn-search { flex-shrink: 0; }
</style>
