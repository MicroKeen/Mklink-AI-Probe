<script setup lang="ts">
import { requestError } from '../lib/requestError'
import { frontendFetch as fetch } from '../lib/frontendControl'

import { computed, onActivated, onBeforeUnmount, onDeactivated, ref, watch } from 'vue'
import { API_BASE } from '../lib/runtimeEndpoint'
import { tr } from '../composables/useLanguage'
import HpmDeviceConfiguration from './HpmDeviceConfiguration.vue'
import { useMklinkApi } from '../composables/useMklinkApi'

const { deviceStatus } = useMklinkApi()

interface ConfigurationField {
  id: string
  label: string
  description: string
  bit_width?: number
  writable?: boolean
  current: number | string | null
  shadow: number | null
}
interface Configuration {
  jtag_otp_write_api?: string
  kind: string
  read_supported: boolean
  reason: string
  fields: ConfigurationField[]
  read_at?: string
  reference_fields?: Record<string, string[]>
  reference_die?: string
  pair_options?: boolean
  stop_options?: boolean
  control_options?: boolean
  register_options?: boolean
  shadow_supported?: boolean
}
const props = withDefaults(defineProps<{
  partNumber: string
  taskFormat?: string
  model: string
  unlockBeforeDownload: boolean
  lockAfterDownload: boolean
  changes?: Record<string, number | string>
  hasFirmware?: boolean
  expanded?: boolean
  hideUserOtp?: boolean
}>(), { hasFirmware: true })
const emit = defineEmits<{ 'update:changes': [value: Record<string, number | string>] }>()
function setField(id: string, event: Event) {
  const value = (event.target as HTMLInputElement).value
  const changes = { ...props.changes }
  if (value === '') delete changes[id]
  else changes[id] = configuration.value?.stop_options || configuration.value?.control_options || configuration.value?.pair_options || id === 'FZ_IWDG_STOP' ? Number(value) : value
  emit('update:changes', changes)
}
const configuration = ref<Configuration | null>(null)
const busy = ref(false)
const error = ref('')
let revision = 0
let controller: AbortController | null = null
const plan = computed(() => [
  ...(props.unlockBeforeDownload ? [tr('解锁并擦除', 'Unlock and erase')] : []),
  ...(props.hasFirmware !== false ? [tr('烧录固件', 'Program firmware')] : []),
  ...(Object.keys(props.changes ?? {}).length ? [tr('写入选项字节', 'Configure option bytes')] : []),
  ...(props.lockAfterDownload ? [tr('加锁', 'Lock')] : []),
].join(' → '))

function cancel() {
  revision++
  controller?.abort()
  controller = null
  busy.value = false
}
async function load(read = false) {
  cancel()
  const requestRevision = revision
  error.value = ''
  // Drop previous readings immediately, including when a refresh fails.
  if (read && configuration.value) {
    configuration.value = { ...configuration.value, read_at: undefined,
      fields: configuration.value.fields.map(field => ({ ...field, current: null, shadow: null })) }
  } else configuration.value = null
  if (!props.partNumber || !props.model) return
  busy.value = true
  controller = new AbortController()
  try {
    const selection = { part_number: props.partNumber, model: props.model, ...(props.taskFormat ? { task_format: props.taskFormat } : {}) }
    const query = new URLSearchParams(selection)
    const response = await fetch(`${API_BASE}/api/device/configuration${read ? '/read' : `?${query}`}`, {
      method: read ? 'POST' : 'GET', signal: controller.signal,
      ...(read ? { headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(selection) } : {}),
    })
    const body = await response.json()
    if (!response.ok) throw new Error(requestError(body.detail, response.status, 'MKLink'))
    if (revision === requestRevision) configuration.value = body
  } catch (e) {
    if (revision === requestRevision) error.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (revision === requestRevision) busy.value = false
  }
}
function display(value: number | string | null, width = 32): string {
  if (value === null) return '—'
  if (typeof value === 'number') return `0x${value.toString(16).toUpperCase().padStart(Math.ceil(width / 4), '0')}`
  if (value === 'unprotected') return tr('未保护', 'Unprotected')
  if (value === 'protected') return tr('已保护', 'Protected')
  if (value === 'permanent') return tr('永久保护', 'Permanent protection')
  return value
}
watch(() => [props.partNumber, props.model, props.taskFormat], () => void load(), { immediate: true })
watch([() => deviceStatus.value.connected, () => deviceStatus.value.port, () => deviceStatus.value.idcode,
  () => deviceStatus.value.probe_id, () => deviceStatus.value.device_generation], () => {
  // A replacement chip can have the same part and IDCODE. A connection change
  // invalidates all target snapshots and destroys the child OTP write plan.
  emit('update:changes', {})
  void load()
})
onDeactivated(() => { cancel(); configuration.value = null })
onActivated(() => { if (!configuration.value && !busy.value) void load() })
onBeforeUnmount(cancel)
</script>

<template>
  <div class="configuration-panel" data-testid="device-configuration">
    <details :open="expanded">
    <summary class="configuration-heading">
      <strong>{{ configuration?.kind === 'otp' || /^HPM/i.test(partNumber) ? tr('HPM OTP 配置', 'HPM OTP Configuration') : tr('选项字节配置', 'Option Bytes Configuration') }}</strong>
    </summary>
      <button class="btn" data-testid="configuration-read" :disabled="busy || !configuration?.read_supported" @click="load(true)">
        {{ busy ? tr('加载中…', 'Loading…') : tr('读取配置', 'Read Configuration') }}
      </button>
    <p v-if="!partNumber || !model">{{ tr('选择芯片和下载器型号后加载配置。', 'Select a chip and probe model to load configuration.') }}</p>
    <p v-if="error" class="configuration-error" role="alert">{{ error }}</p>
    <template v-if="configuration">
      <p v-if="!hideUserOtp || configuration.kind !== 'otp' || !configuration.read_supported">{{ configuration.stop_options ? (configuration.register_options ? tr('仅在 H503 开放状态下修改所选复位行为。', 'Changes the selected reset behavior on an OPEN H503.') : tr('写入所选 USER 位后，下载器按确认电压断电重载。', 'After writing the selected USER bits, the probe power-cycles the target at the confirmed voltage.')) : configuration.control_options ? tr('选择进入低功耗模式时是否复位。写入选项后，下载器会按所选电压恢复目标供电。', 'Choose whether entering low-power mode resets the target. After programming, the probe restores the selected supply voltage.') : configuration.register_options ? tr('STOP 模式下的看门狗可通过 V4 原生任务配置。部署需要下载器支持寄存器选项。', 'The STOP-mode watchdog can be configured in a V4 native job. Deployment requires register option support.') : configuration.reason }}</p>
      <HpmDeviceConfiguration v-if="configuration.kind === 'otp'" :part-number="partNumber" :model="model" :fields="configuration.fields" :read-at="configuration.read_at" :hide-user-otp="hideUserOtp" :write-api="configuration.jtag_otp_write_api" :probe-id="deviceStatus.probe_id" :generation="deviceStatus.device_generation" />
      <template v-else>
      <p v-if="configuration.read_at" data-testid="configuration-timestamp">{{ tr('读取快照', 'Snapshot') }} · {{ configuration.read_at }}</p>
      <div v-if="configuration.fields.length" class="configuration-table">
        <table>
          <thead><tr><th>{{ tr('字段', 'Field') }}</th><th>{{ configuration.kind === 'otp' ? tr('熔丝值', 'Fuse') : tr('读取值', 'Read Value') }}</th><th v-if="configuration.kind === 'otp' || configuration.shadow_supported">{{ configuration.register_options ? tr('待提交值', 'Staged value') : tr('影子值', 'Shadow') }}</th><th>{{ tr('配置目标', 'Target') }}</th></tr></thead>
          <tbody><tr v-for="field in configuration.fields" :key="field.id" :data-testid="`configuration-field-${field.id}`">
            <td :title="field.description"><b>{{ field.id }}</b><small>{{ field.id === 'FZ_IWDG_STOP' ? tr('STOP 模式独立看门狗', 'Independent watchdog in STOP') : field.label }}</small><small>{{ field.id === 'FZ_IWDG_STOP' ? tr('0 冻结，1 继续运行', '0 freezes the watchdog, 1 keeps it running') : (configuration.stop_options || configuration.control_options) && field.writable ? tr('0 进入该模式时复位，1 不触发复位', '0 resets on entry, 1 allows entry without reset') : field.description }}</small></td>
            <td>{{ display(field.current, field.bit_width) }}</td>
            <td v-if="configuration.kind === 'otp' || configuration.shadow_supported">{{ display(field.shadow, field.bit_width) }}</td>
            <td v-if="field.id !== 'RDP' && configuration.kind !== 'otp' && field.writable">
              <select v-if="field.bit_width === 1" :aria-label="field.id" :value="changes?.[field.id] ?? ''" @change="setField(field.id, $event)">
                <option value="">{{ tr('保持', 'Preserve') }}</option><option value="0">0</option><option value="1">1</option>
              </select>
              <input v-else :aria-label="field.id" :value="changes?.[field.id] ?? ''" :placeholder="tr('保持 / 0xFF', 'Preserve / 0xFF')" @input="setField(field.id, $event)">
            </td>
            <td v-else>{{ configuration.kind === 'otp' || field.id !== 'RDP' ? tr('只读', 'Read only') : lockAfterDownload ? tr('加锁', 'Lock') : unlockBeforeDownload ? tr('解锁', 'Unlock') : tr('保持', 'Preserve') }}</td>
          </tr></tbody>
        </table>
      </div>
      </template>
      <details v-if="configuration.reference_fields" data-testid="option-field-reference">
        <summary>{{ tr('厂商选项字段参考', 'Vendor option field reference') }} · {{ configuration.reference_die }}</summary>
        <p>{{ tr('同一芯片标识可能包含多种配置。可修改的字段见上方表格。', 'A die description can cover several configurations. Editable fields appear in the table above.') }}</p>
        <p v-for="(names, register) in configuration.reference_fields" :key="register"><b>{{ register }}</b> · {{ names.join(', ') }}</p>
      </details>
      <p v-if="configuration.kind === 'option_bytes' && configuration.read_supported && plan" data-testid="configuration-plan">{{ tr('执行顺序', 'Operation sequence') }} · {{ plan }}</p>
    </template>
    </details>
    <slot />
  </div>
</template>

<style scoped>
.configuration-panel{margin-top:14px;padding-top:12px;border-top:1px solid var(--border)}
.configuration-heading{cursor:pointer;font-size:12px}
p{font-size:11px;line-height:1.5;color:var(--muted);margin:8px 0}
.configuration-error{color:var(--danger)}
.configuration-help{margin:10px 0;padding:10px;border:1px solid var(--border);border-radius:6px;font-size:12px}
.configuration-table{overflow-x:auto;max-height:360px;border:1px solid var(--border);border-radius:5px}
table{width:100%;border-collapse:collapse;font-size:11px;text-align:left}
th,td{padding:7px;border-bottom:1px solid var(--border-subtle);vertical-align:top}
th{background:var(--bg);position:sticky;top:0;white-space:nowrap}
td:not(:first-child){font-family:var(--font-mono);white-space:nowrap}
td b{font:11px var(--font-mono)}
td small{display:block;min-width:90px;margin-top:3px;color:var(--muted);line-height:1.4}
.configuration-table input,.configuration-table select{width:105px;padding:4px;border:1px solid var(--border);border-radius:4px;color:var(--fg);background:var(--surface);font:11px var(--font-mono)}
</style>
