<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { API_BASE } from '../../lib/runtimeEndpoint'
import ConfirmationDialog from '../ConfirmationDialog.vue'

const props = defineProps<{ probeId: string; generation: number; probeName: string; available: boolean; writable: boolean; supportsConfig: boolean; supportsRecord: boolean; privateRecord?: boolean }>()
const emit = defineEmits<{ busy: [value: boolean] }>()
interface RecordData { source: string; vout_mv: number | null; auto_scan: boolean | null; revision?: string | null }
const saved = ref<RecordData | null>(null)
const boot = ref<RecordData | null>(null)
const voltage = ref('')
const scan = ref('')
const confirmHigh = ref(false)
const confirming = ref(false)
const pending = ref(false)
const error = ref('')
const receipt = ref('')
let active = true
const ready = computed(() => props.available && !pending.value)
const millivolts = computed(() => {
  if (!/^\d{1,4}$/.test(voltage.value)) return null
  const value = Number(voltage.value)
  return value === 0 || (value >= 1201 && value <= 5499) ? value : null
})
const high = computed(() => millivolts.value !== null && millivolts.value >= 5000)
const canSave = computed(() => ready.value && props.supportsConfig && props.writable && saved.value !== null && millivolts.value !== null
  && (scan.value === 'on' || scan.value === 'off') && (!high.value || confirmHigh.value)
  && (saved.value.vout_mv !== millivolts.value || saved.value.auto_scan !== (scan.value === 'on')))
watch([voltage, scan], () => { confirmHigh.value = false; confirming.value = false; receipt.value = '' }, { flush: 'sync' })
watch(canSave, value => { if (!value) confirming.value = false })
onBeforeUnmount(() => { active = false; if (pending.value) emit('busy', false) })

function voltageText(value: number | null) {
  return value === null ? tr('未报告', 'Not reported') : value === 0 ? tr('0 mV（关闭）', '0 mV (off)') : `${value} mV`
}
function scanText(value: boolean | null) {
  return value === null ? tr('未报告', 'Not reported') : value ? tr('开启', 'On') : tr('关闭', 'Off')
}
function bootSource(source: string) {
  const names: Record<string, string> = {
    pending: tr('启动记录尚未就绪', 'Startup record pending'),
    new: props.privateRecord ? tr('已使用下载器保存的开机设置', 'Used startup settings saved on the probe') : tr('已使用 MKLINK.CFG', 'Used MKLINK.CFG'),
    factory_default: tr('已使用固件出厂默认设置', 'Used firmware factory defaults'),
    legacy_py: tr('已执行旧版启动脚本', 'Ran the legacy startup script'),
    legacy_default: tr('已使用旧版缺省设置', 'Used legacy defaults'),
    invalid: props.privateRecord ? tr('开机设置损坏，已关闭供电和自动扫描', 'Invalid startup settings. Power and auto scan disabled') : tr('MKLINK.CFG 损坏，已关闭供电和自动扫描', 'Invalid MKLINK.CFG. Power output and auto scan disabled'),
    io_error: props.privateRecord ? tr('开机设置读取失败，已关闭供电和自动扫描', 'Could not read startup settings. Power and auto scan disabled') : tr('MKLINK.CFG 读取失败，已关闭供电和自动扫描', 'Could not read MKLINK.CFG. Power output and auto scan disabled'),
    legacy_vm_unavailable: tr('旧版启动脚本解释器不可用', 'Legacy startup script interpreter unavailable'),
  }
  return Object.hasOwn(names, source) ? names[source] : tr(`未知启动来源（${source}）`, `Unknown startup source (${source})`)
}
function isMissingFile(source: string) {
  return source === 'missing' || source === 'absent'
}
function parseRecord(record: RecordData, savedFile: boolean) {
  if (typeof record?.source !== 'string' || !record.source ||
      (record.vout_mv !== null && (!Number.isInteger(record.vout_mv) || record.vout_mv !== 0 && (record.vout_mv < 1201 || record.vout_mv > 5499))) ||
      (record.auto_scan !== null && typeof record.auto_scan !== 'boolean')) throw new Error(tr('启动配置响应无效', 'Invalid startup configuration response'))
  if (savedFile && !(record.source === 'new' && record.vout_mv !== null && record.auto_scan !== null
    && typeof record.revision === 'string' && /^[0-9a-f]{64}$/.test(record.revision)
    || isMissingFile(record.source) && record.vout_mv === null && record.auto_scan === null && record.revision === null)) {
    throw new Error(tr('无法确认已保存的启动配置', 'Could not verify the saved startup configuration'))
  }
  return record
}
async function run(action: 'read' | 'save' | 'boot-record') {
  if (!ready.value || (action === 'save' && !canSave.value)) return
  if (action === 'boot-record' ? !props.supportsRecord : !props.supportsConfig) return
  const expectedConfig = saved.value
  const requested = { vout_mv: millivolts.value, auto_scan: scan.value === 'on' }
  const confirmation = high.value && confirmHigh.value ? { confirm_5v: true } : {}
  error.value = ''
  receipt.value = ''
  if (action === 'boot-record') boot.value = null
  pending.value = true
  emit('busy', true)
  confirmHigh.value = false
  try {
    const response = await frontendFetch(`${API_BASE}/api/runtime/control/startup-config/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-MKLink-Probe': props.probeId,
        'X-MKLink-Device-Generation': String(props.generation) },
      body: JSON.stringify(action === 'save' ? { expected_probe_id: props.probeId, expected_config: expectedConfig, ...requested, confirm_user: true, ...confirmation } : {}),
    })
    const result = await response.json()
    if (!active) return
    if (!response.ok) throw new Error(typeof result?.detail === 'string' ? result.detail
      : result?.detail?.hint || result?.detail?.message || `HTTP ${response.status}`)
    const record = parseRecord(result, action !== 'boot-record')
    if (action === 'boot-record') { boot.value = record; return }
    if (action === 'save' && (record.source !== 'new' || record.vout_mv !== requested.vout_mv ||
      record.auto_scan !== requested.auto_scan)) throw new Error(tr('请重新读取文件核对保存结果', 'Read the file again to verify the save result'))
    saved.value = record
    voltage.value = record.vout_mv === null ? '' : String(record.vout_mv)
    scan.value = record.auto_scan === null ? '' : record.auto_scan ? 'on' : 'off'
    if (action === 'save') receipt.value = tr('MKLINK.CFG 已保存，将在下次启动时使用。', 'MKLINK.CFG saved for the next startup.')
  } catch (e) {
    if (active) {
      const reason = String(e instanceof Error ? e.message : e)
      if (action === 'boot-record') error.value = reason
      else {
        saved.value = null
        const hint = action === 'save'
          ? tr('请重新读取已保存配置，核对当前参数后再确认保存。', 'Read the saved configuration again, review the current values, then confirm a new save.')
          : tr('请核对所选下载器及其 USB 磁盘上的 MKLINK.CFG，然后重新读取已保存配置。',
            'Check MKLINK.CFG on the selected probe’s USB volume, then read the saved configuration again.')
        error.value = `${hint} ${reason}`
      }
    }
  } finally {
    if (active) { pending.value = false; emit('busy', false) }
  }
}
function answer(confirmed: boolean) {
  const wasConfirming = confirming.value
  confirming.value = false
  if (wasConfirming && confirmed) void run('save')
}
const summary = computed(() => tr(
  `保存到 ${props.probeName} 的 MKLINK.CFG？下次启动供电：${voltageText(millivolts.value)}，自动扫描：${scanText(scan.value === 'on')}。`,
  `Save MKLINK.CFG on ${props.probeName}? Next startup power: ${voltageText(millivolts.value)}. Auto scan: ${scanText(scan.value === 'on')}.`,
))
</script>

<template>
  <div class="startup">
    <p v-if="supportsConfig">{{ tr('MKLINK.CFG · JSON 格式，下次上电时生效。', 'MKLINK.CFG · JSON settings applied at the next power-on.') }}</p>
    <p v-else-if="!privateRecord">{{ tr('当前固件未提供 JSON 启动配置。', 'This firmware does not provide JSON startup settings.') }}</p>
    <div v-if="supportsConfig" class="actions">
      <button type="button" class="btn btn-sm" data-testid="startup-read" :disabled="!ready" @click="run('read')">{{ tr('读取已保存配置', 'Read saved configuration') }}</button>
    </div>
    <div v-if="saved" class="editor">
      <p v-if="isMissingFile(saved.source)" data-testid="startup-absent">{{ tr('下载器上尚无 MKLINK.CFG。保存将创建该文件。', 'MKLINK.CFG is absent. Saving creates the file.') }}</p>
      <p v-else>{{ tr('已保存的启动供电', 'Saved startup power') }} · {{ voltageText(saved.vout_mv) }} · {{ tr('自动扫描', 'Auto scan') }} {{ scanText(saved.auto_scan) }}</p>
      <div class="actions">
        <label>{{ tr('启动电压（mV）', 'Startup voltage (mV)') }}
          <input v-model="voltage" class="form-input" data-testid="startup-voltage" type="text" inputmode="numeric" :disabled="!ready || !writable" /></label>
        <label>{{ tr('启动时自动扫描', 'Auto scan at startup') }}
          <select v-model="scan" class="form-input" data-testid="startup-scan" :disabled="!ready || !writable">
            <option value="">{{ tr('请选择', 'Select') }}</option><option value="on">{{ tr('开启', 'On') }}</option><option value="off">{{ tr('关闭', 'Off') }}</option>
          </select></label>
      </div>
      <p>{{ tr('输入 0 关闭启动供电，或输入 1201 至 5499 之间的整数。', 'Enter 0 to turn power off at startup, or an integer from 1201 to 5499.') }}</p>
      <label v-if="high"><input v-model="confirmHigh" type="checkbox" data-testid="startup-high" :disabled="!ready || !writable" />
        {{ tr(`已确认目标可承受启动电压 ${millivolts} mV`, `I verified the target accepts ${millivolts} mV at startup`) }}</label>
      <button type="button" class="btn btn-sm" data-testid="startup-save" :disabled="!canSave" @click="confirming = true">{{ tr('保存 MKLINK.CFG', 'Save MKLINK.CFG') }}</button>
    </div>
    <details v-if="supportsRecord" class="boot-record">
      <summary>{{ tr('本次开机记录', 'This boot record') }}</summary>
      <button type="button" class="btn btn-sm" data-testid="boot-read" :disabled="!ready" @click="run('boot-record')">{{ tr('读取开机记录', 'Read boot record') }}</button>
      <p v-if="boot" data-testid="boot-result">{{ bootSource(boot.source) }} · {{ voltageText(boot.vout_mv) }} · {{ tr('自动扫描', 'Auto scan') }} {{ scanText(boot.auto_scan) }}</p>
    </details>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="receipt" role="status">{{ receipt }}</p>
    <ConfirmationDialog v-if="confirming" :message="summary" :accept-label="tr('保存', 'Save')" @answer="answer" />
  </div>
</template>

<style scoped>
.startup, .editor { display: grid; gap: 10px; }
.startup p { margin: 0; color: var(--muted); }
.startup [role=alert] { color: var(--danger); }
.actions, .actions label { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.startup button { justify-self: start; }
.boot-record summary { cursor: pointer; color: var(--muted); }
.boot-record[open] > * + * { margin-top: 8px; }
.editor input[type=text] { width: 7em; }
</style>
