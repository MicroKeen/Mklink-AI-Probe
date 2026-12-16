<script setup lang="ts">
import { displayError } from '../../lib/requestError'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RefreshCw, Sun } from '@lucide/vue'
import { tr } from '../../composables/useLanguage'

type Action = 'read' | 'apply' | 'read-saved' | 'save'
const props = defineProps<{
  probeId: string; available: boolean; writable: boolean; supportsConfig: boolean; privateStorage?: boolean; backlight: boolean
  request: (path: string, body: Record<string, unknown>) => Promise<unknown>
}>()
const emit = defineEmits<{ busy: [value: boolean] }>()
const draft = ref(100)
const current = ref<number | null>(null)
const saved = ref<{ percent: number; revision: string | null } | null>(null)
const edited = ref(false)
const pending = ref(false)
const message = ref('')
const liveError = ref('')
const savedError = ref('')
let active = true
const ready = computed(() => props.available && !pending.value)
const canSave = computed(() => ready.value && props.writable && saved.value !== null &&
  (saved.value.revision === null || saved.value.percent !== draft.value))
onBeforeUnmount(() => { active = false; if (pending.value) emit('busy', false) })

let needCurrent = true
let needSaved = props.supportsConfig && props.writable
let refreshing = false
async function readPending() {
  if (!active || !ready.value || refreshing) return
  refreshing = true
  try {
    if (needCurrent) { needCurrent = false; await run('read') }
    if (active && ready.value && needSaved) { needSaved = false; await run('read-saved') }
  } finally { refreshing = false }
}
function refresh() {
  needCurrent = true
  needSaved = props.supportsConfig && props.writable
  void readPending()
}
watch(ready, available => { if (available) void readPending() }, { immediate: true })

async function run(action: Action) {
  if (!ready.value || (action === 'apply' && !props.writable) || (action === 'save' && !canSave.value)) return
  const requested = draft.value
  const body: Record<string, unknown> = {}
  if (action === 'save' || action === 'apply') Object.assign(body, { expected_probe_id: props.probeId, led_brightness_pct: requested })
  if (action === 'save') body.expected_revision = saved.value?.revision
  pending.value = true
  emit('busy', true)
  const live = action === 'read' || action === 'apply'
  const error = live ? liveError : savedError
  error.value = message.value = ''
  if (live) current.value = null
  else saved.value = null
  try {
    const result = await props.request('/api/runtime/control/led-brightness/' + action, body) as Record<string, unknown> | null
    if (!active) return
    const pct = result?.led_brightness_pct
    if (typeof pct !== 'number' || !Number.isInteger(pct) || pct < 0 || pct > 100 ||
        ((action === 'save' || action === 'apply') && pct !== requested)) {
      throw new Error(tr('下载器亮度回执无效，请重新读取。', 'Invalid brightness response. Read it again.'))
    }
    if (live) {
      current.value = pct
      if (action === 'apply') message.value = props.backlight
        ? tr('屏幕背光亮度已应用。', 'LCD backlight brightness applied.')
        : tr('灯光亮度已应用。', 'LED brightness applied.')
    } else {
      const revision = result?.revision
      if (props.privateStorage && ['device_private', 'factory_default'].includes(String(result?.source))
          && typeof revision === 'string' && /^private-v1:[0-9a-f]{16}$/.test(revision)) {
        saved.value = { percent: pct, revision }
      } else if (!props.privateStorage && result?.source === 'new' && typeof revision === 'string' && /^[a-f0-9]{64}$/.test(revision)) {
        saved.value = { percent: pct, revision }
      } else if (!props.privateStorage && action === 'read-saved' && result?.source === 'missing' && revision === null && pct === 100) {
        saved.value = { percent: pct, revision: null }
      } else {
        throw new Error(tr('无法核对保存的亮度，请重新读取。', 'Could not verify saved brightness. Read it again.'))
      }
      if (action === 'save') message.value = tr('已保存，下次上电时生效。', 'Saved for the next power-on.')
    }
    if (!edited.value && (live || current.value === null)) draft.value = pct
  } catch (e) {
    if (active) error.value = displayError(e)
  } finally {
    if (active) { pending.value = false; emit('busy', false) }
  }
}
</script>

<template>
  <section class="led-pane pane" data-testid="led-brightness">
    <header class="led-heading">
      <h3><Sun :size="18" aria-hidden="true" />{{ backlight ? tr('屏幕背光亮度', 'LCD backlight brightness') : tr('灯光亮度', 'LED brightness') }}</h3>
      <button type="button" class="btn btn-sm led-refresh" data-testid="led-refresh" :disabled="!ready" @click="refresh">
        <RefreshCw :size="14" aria-hidden="true" />{{ tr('刷新', 'Refresh') }}
      </button>
    </header>
    <div class="led-controls">
      <div class="led-adjust">
        <label>
          <span class="led-setting">{{ tr('设定亮度', 'Set brightness') }}
            <strong>{{ draft }}<small>%</small></strong>
          </span>
          <input v-model.number="draft" type="range" min="0" max="100" step="1"
            :aria-label="tr('设定亮度', 'Set brightness')" :aria-valuetext="draft + '%'"
            :style="{ '--level': draft + '%' }" :disabled="!ready || !writable"
            data-testid="led-slider" @input="edited = true" />
        </label>
        <div class="led-scale"><span>{{ tr('0% 关闭', '0% Off') }}</span><span>{{ backlight ? tr('100% 最亮', '100% Maximum') : tr('100% 原灯效', '100% Original brightness') }}</span></div>
      </div>
      <div class="led-actions">
        <div class="led-row">
          <span>{{ tr('当前亮度', 'Current brightness') }}</span>
          <strong data-testid="led-current">{{ current === null ? '—' : current + '%' }}</strong>
          <button type="button" class="btn btn-sm btn-primary" data-testid="led-apply" :disabled="!ready || !writable || current === draft" @click="run('apply')">{{ tr('立即应用', 'Apply now') }}</button>
        </div>
        <div v-if="supportsConfig" class="led-row">
          <span>{{ tr('下次启动', 'Next startup') }}</span>
          <strong data-testid="led-saved">{{ saved ? saved.percent + '%' : '—' }}</strong>
          <button type="button" class="btn btn-sm" data-testid="led-save" :disabled="!canSave" @click="run('save')">{{ tr('保存启动亮度', 'Save startup brightness') }}</button>
        </div>
      </div>
    </div>
    <p v-if="saved && saved.revision === null">{{ backlight
      ? tr('保存将创建 MKLINK.CFG，沿用出厂设置（3300 mV，自动扫描和 VREF 跟随开启）。', 'Saving creates MKLINK.CFG with factory settings (3300 mV, auto scan and VREF following on).')
      : tr('尚无 MKLINK.CFG。保存将创建文件，沿用出厂启动设置（3300 mV，自动扫描关闭）。', 'MKLINK.CFG is absent. Saving creates it with factory startup settings (3300 mV, auto scan off).') }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="liveError" role="alert">{{ tr('当前亮度', 'Current brightness') }} · {{ liveError }}</p>
    <p v-if="savedError" role="alert">{{ tr('启动亮度', 'Startup brightness') }} · {{ savedError }}</p>
  </section>
</template>

<style scoped>
.led-pane { display: grid; gap: 16px; padding: 16px; border: 1px solid var(--border); border-radius: var(--radius); }
.led-heading, .led-heading h3, .led-refresh, .led-setting, .led-scale { display: flex; align-items: center; }
.led-heading, .led-setting, .led-scale { justify-content: space-between; gap: 12px; }
.led-heading h3 { margin: 0; gap: 8px; }
.led-heading h3 svg { color: var(--accent); }
.led-refresh { gap: 5px; }
.led-controls { display: grid; align-items: center; gap: 16px; min-width: 0; }
.led-adjust { min-width: 0; }
.led-setting { color: var(--fg); font-weight: 500; }
.led-setting strong { color: var(--accent); font-size: 26px; line-height: 1.15; }
.led-setting small { font-size: 14px; margin-inline-start: 2px; }
.led-pane strong { font-variant-numeric: tabular-nums; }
.led-adjust input {
  display: block; appearance: none; width: 100%; margin: 4px 0 0; height: 26px;
  background: transparent; cursor: pointer; accent-color: var(--accent);
}
.led-adjust input::-webkit-slider-runnable-track {
  height: 5px; border-radius: 4px;
  background: linear-gradient(to right, var(--accent) var(--level), var(--border) var(--level));
}
.led-adjust input::-webkit-slider-thumb {
  appearance: none; width: 16px; height: 16px; margin-top: -5.5px; border-radius: 50%;
  background: var(--surface); border: 3px solid var(--accent);
}
.led-adjust input::-moz-range-track { height: 5px; border-radius: 4px; background: var(--border); }
.led-adjust input::-moz-range-progress { height: 5px; border-radius: 4px; background: var(--accent); }
.led-adjust input::-moz-range-thumb { width: 10px; height: 10px; border: 3px solid var(--accent); border-radius: 50%; background: var(--surface); }
.led-adjust input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 4px; }
.led-adjust input:disabled { cursor: not-allowed; opacity: .55; }
.led-scale { color: var(--muted); font-size: 12px; }
.led-actions { display: grid; grid-template-columns: minmax(0, 1fr) 4ch max-content; align-items: center; gap: 8px 12px; border-top: 1px solid var(--border); padding-top: 12px; }
.led-row { display: contents; }
.led-row span { color: var(--muted); }
.led-row strong { text-align: end; }
.led-row .btn { justify-self: stretch; }
.led-pane p { margin: 0; color: var(--muted); }
.led-pane [role=alert] { color: var(--danger); }
@container (min-width: 660px) {
  .led-controls { grid-template-columns: 1.15fr 1fr; gap: 24px; }
  .led-actions { padding: 0 0 0 24px; border-top: 0; border-inline-start: 1px solid var(--border); }
}
@media (forced-colors: active) {
  .led-adjust input { appearance: auto; }
  .led-adjust input::-webkit-slider-thumb { appearance: auto; }
}
</style>
