<template>
  <div class="memory-tab">
    <SetupHint
      v-if="!deviceConnected"
      kind="device"
      :message="tr('内存读写只需要 MKLink 设备连接。', 'Memory access only requires an MKLink device connection.')"
      :primary-label="tr('连接设备', 'Connect Device')"
      :busy="connecting"
      @primary="quickConnect"
    />
    <template v-else>
      <div v-if="entries.size" class="address-list" role="group" :aria-label="tr('已读地址', 'Read addresses')">
        <span v-for="[key] in entries" :key="key" class="address-chip" :class="{ selected: key === selected }">
          <button type="button" :aria-pressed="key === selected" @click="selectAddress(key)">{{ key }}</button>
          <button type="button" class="remove-address" :aria-label="tr('移除地址 ', 'Remove address ') + key"
            :disabled="busy" @click="removeAddress(key)"><X :size="12" aria-hidden="true" /></button>
        </span>
        <button type="button" class="btn add-address" @click="newAddress"><Plus :size="14" aria-hidden="true" />{{ tr('新地址', 'New address') }}</button>
      </div>
      <div class="mem-controls">
        <form class="mem-controls" @submit.prevent="doRead()">
          <input ref="addressInput" class="form-input addr-input" v-model="address" :aria-label="tr('读取地址', 'Read address')"
            placeholder="0x20000000" required @input="editAddress" />
          <label class="read-size"><input class="form-input size-input" v-model.number="size" type="number" min="1" max="4096" required @input="editAddress" />{{ tr('字节', 'bytes') }}</label>
          <button type="submit" class="btn btn-primary" :disabled="busy || !canRead">{{ tr('读取', 'Read') }}</button>
        </form>
        <label class="refresh-control"><input type="checkbox" v-model="autoRefresh" data-testid="memory-auto-refresh"
          :disabled="!autoRefresh && (!canRead || !periodMs)" />{{ tr('自动刷新', 'Auto-refresh') }}</label>
        <label class="refresh-control">{{ tr('间隔', 'Interval') }}
          <input v-model.number="intervalSeconds" type="number" min="0.001" max="2147483.647" step="any"
            class="form-input size-input" data-testid="memory-refresh-interval" :aria-invalid="periodMs === null" />{{ tr('秒', 's') }}
        </label>
        <span v-if="!periodMs" class="interval-error" role="status">{{ tr('请输入 0.001 至 2147483.647 秒。', 'Enter 0.001 to 2147483.647 seconds.') }}</span>
      </div>
      <div :hidden="!active" class="mem-result">
        <div class="last-read">{{ tr('上次读取', 'Last read') }} · {{ active?.readAt.toLocaleTimeString() }}</div>
        <HexMemoryView :data-hex="active?.result.data_hex ?? ''" :previous-hex="active?.previousHex" :base-address="active?.result.address" />
      </div>
      <div class="mem-write" v-if="active">
        <h4>{{ tr('写入内存', 'Write Memory') }}</h4>
        <div class="mem-controls">
          <input class="form-input addr-input" v-model="active.writeAddr" :aria-label="writeAddressLabel" :placeholder="writeAddressLabel" />
          <input class="form-input" v-model="active.writeHex" :aria-label="writeDataLabel" :placeholder="writeDataLabel" />
          <button class="btn" @click="doWrite" :disabled="busy || !active.writeAddr.trim() || !active.writeHex.trim()">{{ tr('写入', 'Write') }}</button>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Plus, X } from '@lucide/vue'
import { useDeviceApi } from '../../composables/useDashboard'
import { useToast } from '../../composables/useToast'
import { useDashboardSetup } from '../../composables/useDashboardSetup'
import { useMklinkApi } from '../../composables/useMklinkApi'
import HexMemoryView from './HexMemoryView.vue'
import SetupHint from './SetupHint.vue'
import type { MemoryReadResult } from '../../types/mklink'
import { tr } from '../../composables/useLanguage'

const props = withDefaults(defineProps<{ deviceConnected: boolean; visible?: boolean }>(), { visible: true })

// Keep the same field names for keyboard users and existing panel automation.
const writeAddressLabel = computed(() => tr('地址', 'Address'))
const writeDataLabel = computed(() => tr('十六进制数据 (如: 0102A0FF)', 'Hex data (e.g. 0102A0FF)'))
const device = useDeviceApi()
const toast = useToast()
const { connecting, quickConnect } = useDashboardSetup()
const { deviceStatus } = useMklinkApi()
interface MemoryEntry {
  result: MemoryReadResult
  previousHex?: string
  readAt: Date
  writeAddr: string
  writeHex: string
}
const entries = ref(new Map<string, MemoryEntry>())
const selected = ref<string | null>(null)
const active = computed(() => selected.value === null ? undefined : entries.value.get(selected.value))
const addressInput = ref<HTMLInputElement | null>(null)
const address = ref('0x20000000')
const size = ref<number | ''>(64)
const busy = ref(false)
const autoRefresh = ref(false)
const intervalSeconds = ref<number | ''>(1)
const periodMs = computed(() => {
  const s = intervalSeconds.value
  return typeof s === 'number' && s >= 0.001 && s <= 2147483.647 ? Math.round(s * 1000) : null
})
const canRead = computed(() => props.deviceConnected && !!address.value.trim() &&
  typeof size.value === 'number' && Number.isInteger(size.value) && size.value >= 1 && size.value <= 4096)
const documentVisible = ref(!document.hidden)
function syncVisibility() { documentVisible.value = !document.hidden }
onMounted(() => document.addEventListener('visibilitychange', syncVisibility))
let lastReadStarted = -Infinity
let session = 0
let selection = 0

function editAddress() {
  autoRefresh.value = false
  selection++
  selected.value = null
}
function selectAddress(key: string) {
  selection++
  selected.value = key
  address.value = key
  size.value = entries.value.get(key)!.result.size
}
function newAddress() {
  editAddress()
  address.value = ''
  addressInput.value?.focus()
}
function removeAddress(key: string) {
  const keys = [...entries.value.keys()]
  const index = keys.indexOf(key)
  entries.value.delete(key)
  if (selected.value !== key) return
  const neighbor = keys[index + 1] ?? keys[index - 1]
  if (neighbor) selectAddress(neighbor)
  else newAddress()
}
function clearSession() {
  session++
  editAddress()
  entries.value.clear()
  busy.value = false
  address.value = '0x20000000'
  size.value = 64
}
watch([() => props.deviceConnected, () => deviceStatus.value.probe_id ?? deviceStatus.value.port,
  () => deviceStatus.value.device_generation], clearSession, { flush: 'sync' })
onBeforeUnmount(() => {
  session++
  document.removeEventListener('visibilitychange', syncVisibility)
})

watch([autoRefresh, periodMs, () => props.visible, documentVisible, busy, canRead, selected], (_, __, onCleanup) => {
  if (!autoRefresh.value || !periodMs.value || !props.visible || !documentVisible.value || busy.value || !canRead.value) return
  const wait = Math.max(0, periodMs.value - (performance.now() - lastReadStarted))
  const timer = window.setTimeout(() => void doRead(true), wait)
  onCleanup(() => window.clearTimeout(timer))
})

function remember(result: MemoryReadResult) {
  const entry = entries.value.get(result.address)
  if (entry) {
    entry.previousHex = entry.result.data_hex
    entry.result = result
    entry.readAt = new Date()
  } else {
    entries.value.set(result.address, { result, readAt: new Date(), writeAddr: result.address, writeHex: '' })
  }
}

async function doRead(automatic = false) {
  if (busy.value || !canRead.value || typeof size.value !== 'number') return
  lastReadStarted = performance.now()
  const requestedSession = session
  const requestedSelection = selection
  busy.value = true
  try {
    const result = await device.readMemory(address.value.trim(), size.value) as MemoryReadResult
    if (session !== requestedSession) return
    remember(result)
    if (selection === requestedSelection) selectAddress(result.address)
  } catch (e: unknown) {
    if (session === requestedSession && (!automatic || selection === requestedSelection)) {
      if (automatic) autoRefresh.value = false
      toast.error(e instanceof Error ? e.message : String(e))
    }
  } finally {
    if (session === requestedSession) busy.value = false
  }
}

async function doWrite() {
  const entry = active.value
  if (busy.value || !props.deviceConnected || !entry?.writeHex.trim() || !entry.writeAddr.trim()) return
  const requestedSession = session
  busy.value = true
  try {
    await device.writeMemory(entry.writeAddr, entry.writeHex.replace(/\s/g, ''))
    if (session !== requestedSession) return
    toast.success(tr('写入成功', 'Write successful'))
    lastReadStarted = performance.now()
    const result = await device.readMemory(entry.result.address, entry.result.size) as MemoryReadResult
    if (session === requestedSession) remember(result)
  } catch (e: unknown) {
    if (session === requestedSession) toast.error(e instanceof Error ? e.message : String(e))
  } finally {
    if (session === requestedSession) busy.value = false
  }
}
</script>

<style scoped>
.memory-tab { container: memory / inline-size; min-width: 0; display: flex; flex-direction: column; gap: var(--section-gap, 12px); }
.mem-controls, .address-list { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.refresh-control { display: inline-flex; align-items: center; gap: 5px; }
.interval-error { color: var(--danger); }
.address-chip { display: inline-flex; align-items: stretch; border: 1px solid var(--border); border-radius: 6px; color: var(--fg); }
.address-chip.selected { border-color: var(--accent); color: var(--accent); background: var(--surface); }
.address-chip button { display: inline-flex; align-items: center; background: transparent; border: 0; color: inherit; padding: 5px 8px; cursor: pointer; font: 12px var(--font-mono, monospace); }
.address-chip .remove-address { padding: 4px; margin-right: 2px; color: var(--muted); }
.address-chip button:focus-visible, .add-address:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.add-address, .read-size { display: inline-flex; align-items: center; gap: 5px; }
.read-size, .last-read { color: var(--muted); font-size: 12px; }
.last-read { margin-bottom: 6px; }
.addr-input { width: 140px; }
.size-input { width: 80px; }
.mem-result { margin-top: 4px; }
.mem-write { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 12px; }
.mem-write h4 { margin: 0 0 8px; font-size: 13px; }
.alert-warn { color: var(--warn); padding: 8px; border: 1px solid var(--warn); border-radius: 4px; }

.address-list { max-height: 7rem; overflow-y: auto; }
.mem-controls { min-width: 0; }
.mem-write input { min-width: 0; }
@media (max-height: 700px) {
  .memory-tab { gap: 5px; }
}
@container memory (max-width: 720px) {
  .last-read { margin-bottom: 2px; }
  .mem-write h4 { margin-bottom: 4px; }
  .mem-write { margin-top: 0; padding-top: 6px; }
  .mem-write .addr-input { flex: 0 1 140px; }
  .mem-write .form-input:not(.addr-input) { flex: 1 1 150px; }
  .address-list { max-height: 4rem; }
  .mem-result { margin-top: 0; }
}

</style>
