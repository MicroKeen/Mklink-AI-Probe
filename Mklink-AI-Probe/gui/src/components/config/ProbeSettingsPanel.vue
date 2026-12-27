<script lang="ts">
export interface ProbeSettings {
  product?: string
  firmware_version?: string
  power_control?: boolean
  power_read?: boolean
  startup_storage?: string
  startup?: boolean
  startup_record?: boolean
  brightness?: boolean
  led_brightness?: boolean
  buzzer?: boolean
  light?: boolean
}
</script>

<script setup lang="ts">
import { displayError, requestError } from '../../lib/requestError'
import { computed, onUnmounted, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { API_BASE } from '../../lib/runtimeEndpoint'
import ConfirmationDialog from '../ConfirmationDialog.vue'
import StartupConfigPanel from './StartupConfigPanel.vue'
import PrivateStartupPanel from './PrivateStartupPanel.vue'
import LedBrightnessPanel from './LedBrightnessPanel.vue'

const props = defineProps<{
  probeId: string; generation?: number; stable?: boolean; present: boolean; connected: boolean; busy: boolean
  remote: boolean; fieldControls?: boolean; alias?: string; port?: string; settings?: ProbeSettings
}>()
const identity = computed(() => props.present && props.probeId && Number.isInteger(props.generation)
  ? JSON.stringify([props.probeId, props.generation, props.connected, props.stable, props.remote, props.fieldControls]) : '')
const queriedSettings = ref<ProbeSettings | null>(null)
const probeSettings = computed(() => props.connected ? props.settings : queriedSettings.value)
const voltage = ref('')
const fiveVolts = ref(false)
const prompt = ref<'on' | 'off' | null>(null)
const pending = ref(false)
const startupPending = ref(false)
const ledPending = ref(false)
const receipt = ref('')
const error = ref('')
interface Measurement { current_supported: boolean; voltage_mv: number | null; current_ma: number | null; power_mw: number | null }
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
  ledPending.value = false
  receipt.value = ''
  error.value = ''
  measurement.value = null
}
watch(identity, clearSelection, { flush: 'sync' })
watch(voltage, () => { fiveVolts.value = false; prompt.value = null })
onUnmounted(() => { revision++ })

const canControl = computed(() => !props.remote || (props.fieldControls === true && props.connected))
const ready = computed(() => !!identity.value && canControl.value && !props.busy && !pending.value && !startupPending.value && !ledPending.value)
const canWrite = computed(() => ready.value && props.stable === true && probeSettings.value?.power_control === true)
const canRead = computed(() => ready.value && probeSettings.value?.power_read === true)
const canEnable = computed(() => canWrite.value && ['1800', '3300', '5000'].includes(voltage.value)
  && (voltage.value !== '5000' || fiveVolts.value))
watch(canWrite, value => { if (!value) prompt.value = null })
const probeName = computed(() => [props.alias, props.probeId, props.port].filter(Boolean).join(' · '))
const probeSummary = computed(() => {
  const settings = probeSettings.value
  const version = typeof settings?.firmware_version === 'string' ? settings.firmware_version.replace(/^v(?=\d)/i, '') : ''
  return [settings?.product || props.alias, version && tr(`固件 ${version}`, `Firmware ${version}`), props.port].filter(Boolean).join(' · ')
})
const confirmation = computed(() => prompt.value === 'off'
  ? tr(`立即关闭 ${probeName.value} 的目标供电？`, `Turn off target power on ${probeName.value} now?`)
  : tr(`通过 ${probeName.value} 立即向目标输出 ${voltage.value} mV？`, `Apply ${voltage.value} mV to the target using ${probeName.value} now?`))

function availability(value?: boolean) {
  if (value === true) return tr('固件支持，客户端尚未接入', 'Supported by firmware · client support pending')
  return value === false ? tr('当前固件不支持', 'Unsupported by this firmware') : tr('固件未报告能力', 'Capability not reported')
}
const accessories = computed(() => [
  { name: tr('亮度', 'Brightness'), value: !probeSettings.value?.led_brightness && probeSettings.value?.brightness },
  { name: tr('蜂鸣器', 'Buzzer'), value: probeSettings.value?.buzzer },
  { name: tr('灯光', 'Lighting'), value: probeSettings.value?.light },
].filter(row => probeSettings.value?.product !== 'V3' && row.value === true))

async function request(path: string, body: Record<string, unknown>) {
  const response = await frontendFetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-MKLink-Probe': props.probeId,
      'X-MKLink-Device-Generation': String(props.generation) },
    body: JSON.stringify(body),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(requestError(result?.detail, response.status, 'MKLink'))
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
      !['product', 'firmware_version', 'power_control', 'power_read', 'startup', 'startup_record'].some(key => key in result)) {
      throw new Error(tr('无法确认下载器信息', 'Could not verify probe information'))
    }
    queriedSettings.value = result
  } catch (e) {
    if (current === revision) error.value = displayError(e)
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
    if (current === revision) error.value = tr('请核对实际供电状态。', 'Check the actual power state.') + ' ' + displayError(e)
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
    if (current === revision) error.value = displayError(e)
  } finally { if (current === revision) pending.value = false }
}
function measured(value: number | null, unit: string) {
  return value === null ? tr('无实测值', 'No measurement') : `${value} ${unit}`
}
</script>

<template>
  <section class="card probe-settings" data-testid="probe-settings">
    <header class="binding">
      <h2>{{ tr('下载器参数', 'Probe parameters') }}</h2>
      <div v-if="identity" class="bound-identity" data-testid="bound-probe">
        <span data-testid="probe-summary">{{ probeSummary }}</span>
        <details class="identity-details">
          <summary>{{ tr('设备标识', 'Device identity') }}</summary>
          <dl>
            <template v-if="alias"><dt>{{ tr('本机别名', 'Local alias') }}</dt><dd>{{ alias }}</dd></template>
            <dt>USB ID</dt><dd>{{ probeId }}</dd>
          </dl>
        </details>
      </div>
    </header>
    <p v-if="!identity">{{ remote ? tr('现场下载器尚未就绪。', 'Site probe is not ready.') : tr('当前没有可用的本地下载器。', 'No local probe is currently available.') }}</p>
    <template v-else>
      <button v-if="!remote && !connected && !queriedSettings" type="button" class="btn btn-sm" data-testid="settings-identity" :disabled="!ready" @click="readIdentity">{{ tr('读取下载器信息', 'Read probe information') }}</button>
      <p v-if="remote && !canControl">{{ tr('请在现场确认下载器连接。', 'Confirm the probe connection at the site.') }}</p>
      <p v-if="remote && canControl" class="remote-power">{{ tr('操作会影响现场设备。更改供电前请与现场核对电压和接线。', 'Changes affect the site device. Confirm voltage and wiring with the site before changing power.') }}</p>
      <p v-else-if="busy">{{ tr('下载器正在采集或执行任务。请在空闲时操作。', 'The probe is busy. Wait until it is idle.') }}</p>
      <p v-if="stable !== true">{{ stable === false
        ? tr('下载器缺少唯一 USB 序列号，供电和启动配置仅可读取。', 'This probe lacks a unique USB serial number. Power and startup configuration are read-only.')
        : tr('无法确认下载器的唯一 USB 身份，供电和启动配置仅可读取。', 'The probe’s unique USB identity is unverified. Power and startup configuration are read-only.') }}</p>
      <p v-if="error && !connected && !queriedSettings" role="alert">{{ error }}</p>
      <div v-if="connected || queriedSettings" class="settings-panes">
        <section class="pane" data-testid="startup-section">
          <h3>{{ tr('下次启动配置', 'Next startup') }}</h3>
          <PrivateStartupPanel v-if="probeSettings?.startup_storage === 'private' && generation !== undefined" :key="identity || probeId"
            :probe-id="probeId" :probe-name="probeName" :available="ready" :writable="stable === true"
            :v3="probeSettings.product === 'V3'" :standalone-brightness="!probeSettings.led_brightness" :request="request" @busy="startupPending = $event" />
          <StartupConfigPanel v-else-if="(probeSettings?.startup === true || probeSettings?.startup_record === true) && generation !== undefined" :key="`${identity}:${probeSettings?.startup}:${probeSettings?.startup_record}`"
            :probe-id="probeId" :generation="generation" :probe-name="probeName" :writable="stable === true"
            :supports-config="probeSettings?.startup === true" :supports-record="probeSettings?.startup_record === true"
            :available="canControl && !busy && !pending && !ledPending" @busy="startupPending = $event" />
          <p v-else>{{ availability(probeSettings?.startup) }}</p>
          <StartupConfigPanel v-if="probeSettings?.startup_storage === 'private' && probeSettings.startup_record && generation !== undefined"
            :key="`private-boot:${identity}`" :probe-id="probeId" :generation="generation" :probe-name="probeName"
            :available="ready" :writable="false" :supports-config="false" supports-record private-record @busy="startupPending = $event" />
        </section>
        <section class="pane" data-testid="live-power-section">
          <h3>{{ tr('即时供电', 'Live target power') }}</h3>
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
          <p v-if="receipt" role="status">{{ receipt }}</p>
          <p v-if="error" role="alert">{{ error }}</p>
          <div v-if="probeSettings?.power_read === true" class="telemetry">
            <div class="measurement-heading">
              <h4>{{ tr('输出实测', 'Measured output') }}</h4>
              <button class="btn btn-sm" type="button" data-testid="power-read" :disabled="!canRead" @click="readPower">{{ tr('读取实测值', 'Read measurement') }}</button>
            </div>
            <dl v-if="measurement" data-testid="power-result">
              <div><dt>{{ tr('电压', 'Voltage') }}</dt><dd>{{ measured(measurement.voltage_mv, 'mV') }}</dd></div>
              <div v-if="measurement.current_supported"><dt>{{ tr('电流', 'Current') }}</dt><dd>{{ measured(measurement.current_ma, 'mA') }}</dd></div>
              <div v-if="measurement.current_supported"><dt>{{ tr('功率', 'Power') }}</dt><dd>{{ measured(measurement.power_mw, 'mW') }}</dd></div>
            </dl>
            <p v-else>{{ tr('尚无本次实测读数', 'No measurement taken') }}</p>
          </div>
          <p v-else>{{ tr('供电测量', 'Power measurement') }} · {{ availability(probeSettings?.power_read) }}</p>
        </section>
      </div>
      <LedBrightnessPanel v-if="probeSettings?.led_brightness === true && ['V3', 'V4', 'HPMLink'].includes(probeSettings.product || '')"
        :key="identity + ':' + probeSettings.product" :backlight="probeSettings.product !== 'V3'"
        :probe-id="probeId" :available="canControl && !busy && !pending && !startupPending" :writable="stable === true"
        :private-storage="probeSettings.startup_storage === 'private'" :supports-config="probeSettings.startup === true" :request="request" @busy="ledPending = $event" />
      <details v-if="accessories.length">
        <summary>{{ tr('灯光与声音', 'Lights and sound') }}</summary>
        <dl><template v-for="row in accessories" :key="row.name"><dt>{{ row.name }}</dt><dd>{{ availability(row.value) }}</dd></template></dl>
      </details>
    </template>
    <ConfirmationDialog v-if="prompt" :message="confirmation" @answer="apply" />
  </section>
</template>

<style scoped>
.probe-settings { display: grid; gap: 16px; margin-bottom: 16px; container-type: inline-size; }
.probe-settings h2, .probe-settings h3, .probe-settings p, .probe-settings dl, .probe-settings dd { margin: 0; }
.settings-panes { display: grid; gap: 16px; }
.pane { display: grid; align-content: start; gap: 12px; padding: 16px; border: 1px solid var(--border); border-radius: var(--radius); min-width: 0; }
.telemetry { border-top: 1px solid var(--border); padding-top: 12px; display: grid; gap: 10px; }
.measurement-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.measurement-heading h4 { margin: 0; font-size: 14px; }
.probe-settings .telemetry dl { display: flex; gap: 12px 20px; flex-wrap: wrap; }
.telemetry dt { font-size: 12px; }
.telemetry dd { font-variant-numeric: tabular-nums; font-size: 16px; font-weight: 600; }
.binding { justify-content: space-between; }
.bound-identity { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 12px; min-width: 0; }
.identity-details { font-size: 12px; }
.identity-details dl { margin-top: 8px; overflow-wrap: anywhere; }
.binding span { font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
.probe-settings summary { cursor: pointer; }
@container (min-width: 720px) { .settings-panes { grid-template-columns: minmax(0,1fr) minmax(0,1fr); } }
.probe-settings p, .probe-settings dt { color: var(--muted); }
.probe-settings [role=alert] { color: var(--danger); }
.probe-settings button { justify-self: start; }
.binding, .controls, .controls label { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pane select { max-width: 100%; }
.probe-settings dl { display: grid; grid-template-columns: max-content 1fr; gap: 8px 14px; }
</style>
