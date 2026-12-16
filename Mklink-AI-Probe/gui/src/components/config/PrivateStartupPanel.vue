<script setup lang="ts">
import { displayError } from '../../lib/requestError'
import { computed, onBeforeUnmount, ref } from 'vue'
import { tr } from '../../composables/useLanguage'
import ConfirmationDialog from '../ConfirmationDialog.vue'

const props = defineProps<{
  probeId: string
  probeName: string
  available: boolean
  writable: boolean
  v3: boolean
  standaloneBrightness: boolean
  request: (path: string, body: Record<string, unknown>) => Promise<unknown>
}>()
const emit = defineEmits<{ busy: [value: boolean] }>()
interface Values { vout_mv: number; auto_scan: boolean; auto_follow_vref: boolean; led_brightness_pct: number }
interface Snapshot extends Values { source: string; revision: string }
const saved = ref<Snapshot | null>(null)
const voltage = ref('')
const scan = ref(false)
const follow = ref(false)
const brightness = ref(0)
const pending = ref(false)
const confirming = ref(false)
const highConfirmed = ref(false)
const error = ref('')
const message = ref('')
let active = true
onBeforeUnmount(() => { active = false; if (pending.value) emit('busy', false) })
const validVoltage = (v: number) => Number.isInteger(v) && (v === 0 || (v >= 1201 && v <= 5499))
const changes = computed(() => {
  const next: Partial<Values> = {}
  const old = saved.value
  if (!old) return next
  if (Number(voltage.value) !== old.vout_mv) next.vout_mv = Number(voltage.value)
  if (scan.value !== old.auto_scan) next.auto_scan = scan.value
  if (!props.v3 && follow.value !== old.auto_follow_vref) next.auto_follow_vref = follow.value
  if (props.standaloneBrightness && brightness.value !== old.led_brightness_pct) next.led_brightness_pct = brightness.value
  return next
})
const brightnessLabel = computed(() => props.v3 ? tr('启动灯光亮度', 'Startup LED brightness') : tr('启动背光亮度', 'Startup backlight'))
const high = computed(() => (changes.value.vout_mv ?? 0) >= 5000)
const ready = computed(() => props.available && !pending.value)
const canSave = computed(() => ready.value && props.writable && /^\d{1,4}$/.test(voltage.value) && validVoltage(Number(voltage.value)) &&
  (!props.standaloneBrightness || (Number.isInteger(brightness.value) && brightness.value >= 0 && brightness.value <= 100)) &&
  Object.keys(changes.value).length > 0 && (!high.value || highConfirmed.value))
const summary = computed(() => {
  const fields = changes.value
  const items: string[] = []
  const onOff = (v: boolean) => v ? tr('开启', 'on') : tr('关闭', 'off')
  if (fields.vout_mv !== undefined) items.push(tr('供电', 'Power') + ' ' + fields.vout_mv + ' mV')
  if (fields.auto_scan !== undefined) items.push(tr('自动扫描', 'Auto scan') + ' ' + onOff(fields.auto_scan))
  if (fields.auto_follow_vref !== undefined) items.push('VREF ' + onOff(fields.auto_follow_vref))
  if (fields.led_brightness_pct !== undefined) items.push(brightnessLabel.value + ' ' + fields.led_brightness_pct + '%')
  return tr('保存到下载器，下次开机生效？', 'Save on the probe for its next startup?') + ' ' + props.probeName + ' · ' + items.join(' · ')
})
async function run(save: boolean) {
  if (!ready.value || (save && !canSave.value)) return
  const patch = changes.value
  const body = save ? {expected_probe_id: props.probeId, expected_config: saved.value, ...patch,
    confirm_user: true, ...(high.value ? {confirm_5v: highConfirmed.value} : {})} : {}
  pending.value = true
  confirming.value = highConfirmed.value = false
  error.value = message.value = ''
  emit('busy', true)
  try {
    const result = await props.request('/api/runtime/control/startup-config/' + (save ? 'save' : 'read'), body) as Snapshot
    if (!active) return
    if (!result || !['device_private','factory_default'].includes(result.source) || !/^private-v1:[0-9a-f]{16}$/.test(result.revision) ||
      !validVoltage(result.vout_mv) || typeof result.auto_scan !== 'boolean' || typeof result.auto_follow_vref !== 'boolean' || (props.v3 && result.auto_follow_vref) ||
      !Number.isInteger(result.led_brightness_pct) || result.led_brightness_pct < 0 || result.led_brightness_pct > 100 ||
      (save && (result.source !== 'device_private' || Object.entries(patch).some(([k,v]) => result[k as keyof Values] !== v)))) {
      throw new Error(tr('下载器开机设置回执无效，请重新读取。', 'Invalid startup settings reply. Read the settings again.'))
    }
    saved.value = result
    voltage.value = String(result.vout_mv)
    scan.value = result.auto_scan
    follow.value = result.auto_follow_vref
    brightness.value = result.led_brightness_pct
    if (save) message.value = tr('已保存，下次开机生效。', 'Saved for the next startup.')
  } catch (e) {
    if (active) { saved.value = null; error.value = displayError(e) }
  } finally {
    if (active) { pending.value = false; emit('busy', false) }
  }
}
function answer(ok: boolean) {
  confirming.value = false
  if (ok && saved.value) void run(true)
}
</script>
<template>
  <div class="private-startup">
    <button type="button" class="btn btn-sm" data-testid="startup-read" :disabled="!ready" @click="run(false)">{{ tr('读取开机设置', 'Read startup settings') }}</button>
    <template v-if="saved">
      <p>{{ saved.source === 'factory_default' ? tr('出厂开机设置', 'Factory startup settings') : tr('已保存在下载器', 'Saved on the probe') }}</p>
      <fieldset :disabled="!ready || !writable">
        <label>{{ tr('启动电压（mV）', 'Startup voltage (mV)') }} <input v-model="voltage" class="form-input" inputmode="numeric" data-testid="startup-voltage" @input="highConfirmed = false" /></label>
        <small v-if="!/^\d{1,4}$/.test(voltage) || !validVoltage(Number(voltage))">{{ tr('请输入 0（关闭）或 1201–5499 mV。', 'Enter 0 (off) or 1201–5499 mV.') }}</small>
        <label><input type="checkbox" v-model="scan" data-testid="startup-scan" /> {{ tr('启动时自动扫描', 'Auto scan at startup') }}</label>
        <label v-if="!v3"><input type="checkbox" v-model="follow" data-testid="startup-vref" /> {{ tr('启动时跟随 VREF', 'Follow VREF at startup') }}</label>
        <label v-if="standaloneBrightness">{{ brightnessLabel }} <input type="number" v-model.number="brightness" min="0" max="100" /> %</label>
        <label v-if="high"><input type="checkbox" v-model="highConfirmed" data-testid="startup-high" /> {{ tr('已确认目标可承受', 'Target supports') }} {{ voltage }} mV</label>
      </fieldset>
      <button type="button" class="btn btn-sm" data-testid="startup-save" :disabled="!canSave" @click="confirming = true">{{ tr('保存开机设置', 'Save startup settings') }}</button>
    </template>
    <p v-if="error" role="alert">{{ error }}</p><p v-if="message" role="status">{{ message }}</p>
    <ConfirmationDialog v-if="confirming" :message="summary" :accept-label="tr('保存', 'Save')" @answer="answer" />
  </div>
</template>
<style scoped>
.private-startup, fieldset { display: grid; gap: 10px; }
fieldset { padding: 0; border: 0; margin: 0; }
label { display: flex; align-items: center; gap: 6px; }
.form-input { width: 7em; }
button { justify-self: start; }
p { margin: 0; color: var(--muted); }
[role=alert] { color: var(--danger); }
</style>
