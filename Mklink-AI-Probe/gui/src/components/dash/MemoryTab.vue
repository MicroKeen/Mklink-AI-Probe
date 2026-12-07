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
      <form class="mem-controls" @submit.prevent="doRead">
        <input ref="addressInput" class="form-input addr-input" v-model="address" :aria-label="tr('读取地址', 'Read address')"
          placeholder="0x20000000" required @input="editAddress" />
        <label class="read-size"><input class="form-input size-input" v-model.number="size" type="number" min="1" max="4096" required @input="editAddress" />{{ tr('字节', 'bytes') }}</label>
        <button type="submit" class="btn btn-primary" :disabled="busy || !address.trim()">{{ tr('读取', 'Read') }}</button>
      </form>
      <div :hidden="!active" class="mem-result">
        <div class="last-read">{{ tr('上次读取', 'Last read') }} · {{ active?.readAt.toLocaleTimeString() }}</div>
        <HexMemoryView :data-hex="active?.result.data_hex ?? ''" :base-address="active?.result.address" />
      </div>
      <div class="mem-write" v-if="active">
        <h4>{{ tr('写入内存', 'Write Memory') }}</h4>
        <div class="mem-controls">
          <input class="form-input addr-input" v-model="active.writeAddr" :placeholder="tr('地址', 'Address')" />
          <input class="form-input" v-model="active.writeHex" :placeholder="tr('十六进制数据 (如: 0102A0FF)', 'Hex data (e.g. 0102A0FF)')" />
          <button class="btn" @click="doWrite" :disabled="busy || !active.writeAddr.trim() || !active.writeHex.trim()">{{ tr('写入', 'Write') }}</button>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Plus, X } from '@lucide/vue'
import { useDeviceApi } from '../../composables/useDashboard'
import { useToast } from '../../composables/useToast'
import { useDashboardSetup } from '../../composables/useDashboardSetup'
import { useMklinkApi } from '../../composables/useMklinkApi'
import HexMemoryView from './HexMemoryView.vue'
import SetupHint from './SetupHint.vue'
import type { MemoryReadResult } from '../../types/mklink'
import { tr } from '../../composables/useLanguage'

const props = defineProps<{ deviceConnected: boolean }>()

const device = useDeviceApi()
const toast = useToast()
const { connecting, quickConnect } = useDashboardSetup()
const { deviceStatus } = useMklinkApi()
interface MemoryEntry {
  result: MemoryReadResult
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
let session = 0
let selection = 0

function editAddress() {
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
onBeforeUnmount(() => { session++ })

function remember(result: MemoryReadResult) {
  const entry = entries.value.get(result.address)
  if (entry) {
    entry.result = result
    entry.readAt = new Date()
  } else {
    entries.value.set(result.address, { result, readAt: new Date(), writeAddr: result.address, writeHex: '' })
  }
}

async function doRead() {
  if (busy.value || !props.deviceConnected || !address.value.trim() || !size.value || !Number.isInteger(size.value) || size.value < 1 || size.value > 4096) return
  const requestedSession = session
  const requestedSelection = selection
  busy.value = true
  try {
    const result = await device.readMemory(address.value.trim(), size.value) as MemoryReadResult
    if (session !== requestedSession) return
    remember(result)
    if (selection === requestedSelection) selectAddress(result.address)
  } catch (e: unknown) {
    if (session === requestedSession) toast.error(e instanceof Error ? e.message : String(e))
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
.memory-tab { display: flex; flex-direction: column; gap: 12px; }
.mem-controls, .address-list { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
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
</style>
