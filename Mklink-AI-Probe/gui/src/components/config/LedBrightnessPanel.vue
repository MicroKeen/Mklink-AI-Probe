<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'

type Action = 'read' | 'apply' | 'read-saved' | 'save'
const props = defineProps<{
  probeId: string; available: boolean; writable: boolean; supportsConfig: boolean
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
      throw new Error(tr('下载器亮度回执无效，请重新读取。', 'Invalid indicator brightness response. Read it again.'))
    }
    if (live) {
      current.value = pct
      if (action === 'apply') message.value = tr('四灯亮度已立即生效。', 'Indicator brightness applied.')
    } else {
      const revision = result?.revision
      if (result?.source === 'new' && typeof revision === 'string' && /^[a-f0-9]{64}$/.test(revision)) {
        saved.value = { percent: pct, revision }
      } else if (action === 'read-saved' && result?.source === 'missing' && revision === null && pct === 100) {
        saved.value = { percent: pct, revision: null }
      } else {
        throw new Error(tr('无法核对保存的亮度，请重新读取。', 'Could not verify saved brightness. Read it again.'))
      }
      if (action === 'save') message.value = tr('已保存，下次上电时生效。', 'Saved for the next power-on.')
    }
    if (!edited.value && (live || current.value === null)) draft.value = pct
  } catch (e) {
    if (active) error.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (active) { pending.value = false; emit('busy', false) }
  }
}
</script>

<template>
  <section class="led-pane pane" data-testid="led-brightness">
    <div class="led-row"><h3>{{ tr('四灯亮度', 'Indicator brightness') }}</h3>
      <button type="button" class="btn btn-sm" data-testid="led-refresh" :disabled="!ready" @click="refresh">{{ tr('刷新', 'Refresh') }}</button>
    </div>
    <label>
      <span>{{ tr('设定值', 'Set to') }} <strong>{{ draft }}%</strong></span>
      <input v-model.number="draft" type="range" min="0" max="100" step="1" :disabled="!ready || !writable"
        data-testid="led-slider" @input="edited = true" />
    </label>
    <p>{{ tr('0% 关闭四灯，100% 使用原灯效亮度。', '0% turns all four LEDs off. 100% uses the original effect brightness.') }}</p>
    <div class="led-row">
      <span>{{ tr('当前亮度', 'Current') }} <strong data-testid="led-current">{{ current === null ? '—' : current + '%' }}</strong></span>
      <button type="button" class="btn btn-sm" data-testid="led-apply" :disabled="!ready || !writable || current === draft" @click="run('apply')">{{ tr('立即应用', 'Apply now') }}</button>
    </div>
    <div v-if="supportsConfig" class="led-row">
      <span>{{ tr('下次启动', 'Next startup') }} <strong data-testid="led-saved">{{ saved ? saved.percent + '%' : '—' }}</strong></span>
      <button type="button" class="btn btn-sm" data-testid="led-save" :disabled="!canSave" @click="run('save')">{{ tr('保存启动亮度', 'Save startup brightness') }}</button>
    </div>
    <p v-if="saved && saved.revision === null">{{ tr('尚无 MKLINK.CFG。保存将创建文件，沿用出厂启动设置（3300 mV，自动扫描关闭）。', 'MKLINK.CFG is absent. Saving creates it with factory startup settings (3300 mV, auto scan off).') }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="liveError" role="alert">{{ tr('当前亮度', 'Current brightness') }} · {{ liveError }}</p>
    <p v-if="savedError" role="alert">{{ tr('启动亮度', 'Startup brightness') }} · {{ savedError }}</p>
  </section>
</template>

<style scoped>
.led-pane { display: grid; align-content: start; gap: 12px; padding: 16px; border: 1px solid var(--border); border-radius: var(--radius); }
.led-pane h3, .led-pane p { margin: 0; }
.led-pane label { display: grid; gap: 8px; max-width: 28rem; }
.led-pane input { width: 100%; margin: 0; }
.led-pane p { color: var(--muted); }
.led-pane [role=alert] { color: var(--danger); }
.led-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.led-row span { min-width: 8rem; }
.led-pane strong { font-variant-numeric: tabular-nums; }
</style>
