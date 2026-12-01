<script lang="ts">
export interface ProbeSettings {
  product?: string
  firmware_version?: string
  power_control?: boolean
  power_read?: boolean
  startup?: boolean
  brightness?: boolean
  buzzer?: boolean
  light?: boolean
}
</script>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { API_BASE } from '../../lib/runtimeEndpoint'
import ConfirmationDialog from '../ConfirmationDialog.vue'
import StartupConfigPanel from './StartupConfigPanel.vue'

const props = defineProps<{
  probeId: string; generation?: number; stable?: boolean; present: boolean; connected: boolean; busy: boolean
  remote: boolean; alias?: string; port?: string; settings?: ProbeSettings
}>()
const identity = computed(() => props.present && props.probeId && Number.isInteger(props.generation)
  ? JSON.stringify([props.probeId, props.generation, props.connected]) : '')
const queriedSettings = ref<ProbeSettings | null>(null)
const probeSettings = computed(() => props.connected ? props.settings : queriedSettings.value)
const selected = ref('')
function selectBinding(probeId: string, generation: number) {
  if (identity.value && props.probeId === probeId && props.generation === generation) selected.value = identity.value
}
defineExpose({ selectBinding })
const voltage = ref('')
const fiveVolts = ref(false)
const prompt = ref<'on' | 'off' | null>(null)
const pending = ref(false)
const startupPending = ref(false)
const receipt = ref('')
const error = ref('')
interface Measurement { voltage_mv: number | null; current_ma: number | null; power_mw: number | null }
const measurement = ref<Measurement | null>(null)
let revision = 0

function clearSelection() {
  revision++
  queriedSettings.value = null
  voltage.value = ''
  fiveVolts.value = false
  prompt.value = null
  pending.value = false
  startupPending.value = false
  receipt.value = ''
  error.value = ''
  measurement.value = null
}
watch([identity, () => props.remote, () => props.stable], () => { selected.value = ''; clearSelection() }, { flush: 'sync' })
watch(selected, clearSelection, { flush: 'sync' })
watch(voltage, () => { fiveVolts.value = false; prompt.value = null })
onUnmounted(() => { revision++ })

const ready = computed(() => !!identity.value && selected.value === identity.value && !props.remote && !props.busy && !pending.value && !startupPending.value)
const canWrite = computed(() => ready.value && props.stable === true && probeSettings.value?.power_control === true)
const canRead = computed(() => ready.value && probeSettings.value?.power_read === true)
const canEnable = computed(() => canWrite.value && ['1800', '3300', '5000'].includes(voltage.value)
  && (voltage.value !== '5000' || fiveVolts.value))
watch(canWrite, value => { if (!value) prompt.value = null })
const probeName = computed(() => [props.alias, props.probeId, props.port].filter(Boolean).join(' · '))
const confirmation = computed(() => prompt.value === 'off'
  ? tr(`立即关闭 ${probeName.value} 的目标供电？`, `Turn off target power on ${probeName.value} now?`)
  : tr(`通过 ${probeName.value} 立即向目标输出 ${voltage.value} mV？`, `Apply ${voltage.value} mV to the target using ${probeName.value} now?`))

function availability(value?: boolean) {
  if (value === true) return tr('固件支持，客户端尚未接入', 'Supported by firmware · client support pending')
  return value === false ? tr('当前固件不支持', 'Unsupported by this firmware') : tr('固件未报告能力', 'Capability not reported')
}
const accessories = computed(() => [
  { name: tr('亮度', 'Brightness'), value: probeSettings.value?.brightness },
  { name: tr('蜂鸣器', 'Buzzer'), value: probeSettings.value?.buzzer },
  { name: tr('灯光', 'Lighting'), value: probeSettings.value?.light },
].filter(row => probeSettings.value?.product === 'V4' || row.value === true))

async function request(path: string, body: Record<string, unknown>) {
  const response = await frontendFetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-MKLink-Probe': props.probeId,
      'X-MKLink-Device-Generation': String(props.generation) },
    body: JSON.stringify(body),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(typeof result?.detail === 'string' ? result.detail
    : result?.detail?.hint || result?.detail?.message || `HTTP ${response.status}`)
  return result
}

async function readIdentity() {
  if (!ready.value || props.connected || queriedSettings.value) return
  const current = ++revision
  pending.value = true
  error.value = ''
  try {
    const result = await request('/api/runtime/control/startup-config/identity', {})
    if (current !== revision) return
    if (!result || typeof result !== 'object' || Array.isArray(result) ||
      !['product', 'firmware_version', 'power_control', 'power_read', 'startup'].some(key => key in result)) {
      throw new Error(tr('无法确认下载器信息', 'Could not verify probe information'))
    }
    queriedSettings.value = result
  } catch (e) {
    if (current === revision) error.value = String(e instanceof Error ? e.message : e)
  } finally { if (current === revision) pending.value = false }
}

async function apply(confirmed: boolean) {
  const mode = prompt.value
  prompt.value = null
  if (!confirmed || !mode || !canWrite.value || (mode === 'on' && !canEnable.value)) return
  const current = ++revision
  pending.value = true
  receipt.value = ''
  error.value = ''
  measurement.value = null
  const body: Record<string, unknown> = { expected_probe_id: props.probeId, confirm_user: true }
  if (mode === 'on') {
    body.voltage_mv = Number(voltage.value)
    if (voltage.value === '5000') body.confirm_5v = true
  }
  fiveVolts.value = false
  try {
    const result = await request(`/api/probe/set-power-${mode}`, body)
    if (current !== revision) return
    if (result?.ok !== true || result?.acknowledged !== true || result?.code !== 0) {
      throw new Error(tr(`下载器未确认命令（${result?.code ?? '—'}）`, `Command was not acknowledged (${result?.code ?? '—'})`))
    }
    receipt.value = tr('下载器已确认供电命令。请读取实测值核对输出。', 'Probe acknowledged the command. Read the measurement to verify the output.')
  } catch (e) {
    if (current === revision) error.value = tr('请核对实际供电状态。', 'Check the actual power state.') + ' ' + String(e instanceof Error ? e.message : e)
  } finally { if (current === revision) pending.value = false }
}

async function readPower() {
  if (!canRead.value) return
  const current = ++revision
  pending.value = true
  measurement.value = null
  error.value = ''
  try {
    const result = await request('/api/probe/power-read', {})
    if (current !== revision) return
    const fields = ['voltage_mv', 'current_ma', 'power_mw']
    if (typeof result?.current_supported !== 'boolean' || !Number.isInteger(result.sample_age_ms)
      || result.sample_age_ms < 0 || result.sample_age_ms > 1000 || fields.some(key => result[key] !== null
        && (typeof result[key] !== 'number' || !Number.isFinite(result[key]) || result[key] < 0))
      || !result.current_supported && (result.current_ma !== null || result.power_mw !== null)
      || (result.voltage_mv === null || result.current_ma === null) && result.power_mw !== null) {
      throw new Error(tr('实测数据不完整或已过期', 'Incomplete or stale measurement'))
    }
    measurement.value = result
  } catch (e) {
    if (current === revision) error.value = String(e instanceof Error ? e.message : e)
  } finally { if (current === revision) pending.value = false }
}
function measured(value: number | null, unit: string) {
  return value === null ? tr('无实测值', 'No measurement') : `${value} ${unit}`
}
</script>

<template>
  <section class="card probe-settings" data-testid="probe-settings">
    <h2>{{ tr('下载器参数', 'Probe parameters') }}</h2>
    <p v-if="!identity">{{ tr('请先在本地设备中选择在线下载器。', 'Select a present probe under Local device first.') }}</p>
    <template v-else>
      <label class="binding">{{ tr('当前下载器', 'Current probe') }}
        <select v-model="selected" class="form-input" data-testid="settings-probe" :disabled="pending || startupPending">
          <option value="">{{ tr('请选择该下载器', 'Select this probe') }}</option>
          <option :value="identity">{{ probeName }}</option>
        </select>
      </label>
      <template v-if="selected === identity">
        <button v-if="!connected && !queriedSettings" type="button" class="btn btn-sm" data-testid="settings-identity" :disabled="!ready" @click="readIdentity">{{ tr('读取下载器信息', 'Read probe information') }}</button>
        <p v-if="remote">{{ tr('远程窗口仅供查看。请在下载器本机操作。', 'This remote view is read-only. Use the probe host to change settings.') }}</p>
        <p v-else-if="busy">{{ tr('下载器正在采集或执行任务。请在空闲时操作。', 'The probe is busy. Wait until it is idle.') }}</p>
        <p v-if="stable !== true">{{ stable === false
          ? tr('下载器缺少唯一 USB 序列号，供电和启动配置仅可读取。', 'This probe lacks a unique USB serial number. Power and startup configuration are read-only.')
          : tr('无法确认下载器的唯一 USB 身份，供电和启动配置仅可读取。', 'The probe’s unique USB identity is unverified. Power and startup configuration are read-only.') }}</p>
        <p v-if="error" role="alert">{{ error }}</p>
      </template>
      <template v-if="selected === identity && (connected || queriedSettings)">
        <p v-if="probeSettings?.product || probeSettings?.firmware_version">{{ [probeSettings.product, probeSettings.firmware_version].filter(Boolean).join(' · ') }}</p>
        <h3>{{ tr('即时供电', 'Target power') }}</h3>
        <p>{{ tr('供电命令立即作用于当前目标。', 'Power commands take effect immediately on the selected target.') }}</p>
        <template v-if="probeSettings?.power_control === true">
          <div class="controls">
            <label>{{ tr('目标电压', 'Target voltage') }}
              <select v-model="voltage" class="form-input" data-testid="settings-voltage" :disabled="!canWrite">
                <option value="">{{ tr('选择电压', 'Select voltage') }}</option>
                <option v-for="mv in [1800, 3300, 5000]" :key="mv" :value="String(mv)">{{ mv / 1000 }} V</option>
              </select>
            </label>
            <label v-if="voltage === '5000'"><input v-model="fiveVolts" type="checkbox" data-testid="confirm-5v" :disabled="!canWrite" />
              {{ tr('已确认目标可承受 5 V', 'I verified the target accepts 5 V') }}</label>
            <button class="btn btn-sm" type="button" data-testid="power-on" :disabled="!canEnable" @click="prompt = 'on'">{{ tr('开启供电', 'Power on') }}</button>
            <button class="btn btn-sm" type="button" data-testid="power-off" :disabled="!canWrite" @click="prompt = 'off'">{{ tr('关闭供电', 'Power off') }}</button>
          </div>
        </template>
        <p v-else>{{ tr('供电控制', 'Power control') }} · {{ availability(probeSettings?.power_control) }}</p>
        <button v-if="probeSettings?.power_read === true" class="btn btn-sm" type="button" data-testid="power-read" :disabled="!canRead" @click="readPower">{{ tr('读取供电实测值', 'Read power measurement') }}</button>
        <p v-else>{{ tr('供电测量', 'Power measurement') }} · {{ availability(probeSettings?.power_read) }}</p>
        <p v-if="receipt" role="status">{{ receipt }}</p>
        <dl v-if="measurement" data-testid="power-result">
          <dt>{{ tr('电压', 'Voltage') }}</dt><dd>{{ measured(measurement.voltage_mv, 'mV') }}</dd>
          <dt>{{ tr('电流', 'Current') }}</dt><dd>{{ measured(measurement.current_ma, 'mA') }}</dd>
          <dt>{{ tr('功率', 'Power') }}</dt><dd>{{ measured(measurement.power_mw, 'mW') }}</dd>
        </dl>
        <h3>{{ tr('上电启动配置', 'Power-on settings') }}</h3>
        <StartupConfigPanel v-if="probeSettings?.startup === true && generation !== undefined" :key="identity"
          :probe-id="probeId" :generation="generation" :probe-name="probeName" :writable="stable === true" :available="!remote && !busy && !pending"
          @busy="startupPending = $event" />
        <p v-else>{{ availability(probeSettings?.startup) }}</p>
        <template v-if="accessories.length">
          <h3>{{ tr('下载器灯光与声音', 'Probe lights and sound') }}</h3>
          <dl><template v-for="row in accessories" :key="row.name"><dt>{{ row.name }}</dt><dd>{{ availability(row.value) }}</dd></template></dl>
        </template>
      </template>
    </template>
    <ConfirmationDialog v-if="prompt" :message="confirmation" @answer="apply" />
  </section>
</template>

<style scoped>
.probe-settings { display: grid; gap: 12px; margin-bottom: 16px; }
.probe-settings h2, .probe-settings h3, .probe-settings p, .probe-settings dl, .probe-settings dd { margin: 0; }
.probe-settings h3 { border-top: 1px solid var(--border); padding-top: 14px; }
.probe-settings p, .probe-settings dt { color: var(--muted); }
.probe-settings [role=alert] { color: var(--danger); }
.probe-settings button { justify-self: start; }
.binding, .controls, .controls label { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.binding select { max-width: 100%; }
.probe-settings dl { display: grid; grid-template-columns: max-content 1fr; gap: 8px 14px; }
</style>
