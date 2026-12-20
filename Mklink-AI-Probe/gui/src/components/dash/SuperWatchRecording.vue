<template>
  <button class="panel-btn" data-testid="sw-record-toggle" :data-gui-directory-picker="!status.active && canPickLocalDirectory() ? '' : undefined" :class="{ active: status.active }" :disabled="busy || (disabled && !status.active)" @click="status.active ? stop() : showPicker()">{{ status.active ? tr('停止记录', 'Stop recording') : tr('开始记录', 'Start recording') }}</button>
  <span v-if="status.path" class="record-result" :title="status.path">{{ status.active ? (status.samples ? tr('记录中', 'Recording') : tr('等待数据', 'Waiting for data')) : status.state === 'failed' ? tr('保存失败', 'Save failed') : tr('已保存', 'Saved') }} · {{ status.samples || 0 }} {{ tr('条', 'samples') }}</span>
  <button v-if="name !== 'Serial' && status.path" class="panel-btn" data-testid="record-convert" :disabled="busy || status.active || status.export_state === 'generating' || status.export_state === 'completed'" @click="convert">{{ status.export_state === 'failed' ? tr('重新转换', 'Retry export') : name === 'SuperWatch' ? tr('转换为 Excel', 'Convert to Excel') : tr('转换为 TXT', 'Convert to TXT') }}</button>
  <span v-if="status.export_state && status.export_state !== 'pending'" class="record-result" data-testid="record-export-status" :title="status.export_path">{{ status.export_state === 'completed' ? tr('转换完成', 'Export ready') : status.export_state === 'failed' ? tr('转换失败', 'Export failed') : tr('转换中', 'Converting') }}{{ status.export_parts ? ` · ${status.export_parts} ${tr('段', 'parts')}` : '' }}</span>
  <span v-if="status.export_error" role="alert" class="record-error">{{ status.export_error }}</span>
  <span v-if="error || pollingError || status.error" role="alert" class="record-error">{{ displayError(error || pollingError || status.error) }}</span>
  <Teleport :to="guiScope?.ownerDocument?.().body || 'body'">
    <dialog ref="dialog" class="record-dialog" :data-gui-panel-owner="guiScope?.id" @keydown.stop>
      <form @submit.prevent="start">
        <h3>{{ tr('保存 ', 'Save ') + name + tr(' 日志', ' log') }}</h3>
        <p>{{ tr('可先开启记录，再开始采集。日志写入后台电脑的所选目录，停止采集也会完成保存。', 'You can enable recording before acquisition. Logs are saved on the backend computer; stopping acquisition also completes recording.') }}</p>
        <div class="record-path"><input v-model="directory" @input="browseGeneration++" data-testid="sw-record-directory" :aria-label="tr('保存目录', 'Save directory')"><button type="button" @click="browse(directory)">{{ tr('浏览', 'Browse') }}</button></div>
        <div class="record-drives"><button v-for="drive in drives" :key="drive" type="button" @click="browse(drive)">{{ drive }}</button><button type="button" @click="browse(parent)">↑ {{ tr('上一级', 'Parent') }}</button></div>
        <div class="record-folders"><button v-for="dir in dirs" :key="dir.path" type="button" @click="browse(dir.path)">▸ {{ dir.name }}</button></div>
        <p>{{ tr('按后台电脑的本地日期保存 .mklog。跨午夜继续记录，回放时可按日期选文件。', 'Logs are saved by date on the backend computer. Recording continues across midnight. Open a daily .mklog file for playback.') }}</p>
        <p v-if="name !== 'Serial'">{{ name === 'SuperWatch' ? tr('停止后可手动转换为 Excel，时间和变量分列显示；原始记录保留。', 'After stopping, manually convert to Excel with time and variable columns. The original recording is retained.') : tr('停止后可手动转换为带时间戳的 TXT；原始记录保留。', 'After stopping, manually convert to timestamped TXT. The original recording is retained.') }}</p>
        <p v-if="error" role="alert" class="record-error">{{ error }}</p>
        <footer><button type="button" @click="dialog?.close()">{{ tr('取消', 'Cancel') }}</button><button data-testid="sw-record-confirm" :disabled="busy || !directory.trim()">{{ tr('开始记录', 'Start recording') }}</button></footer>
      </form>
    </dialog>
  </Teleport>
</template>

<script setup lang="ts">
import { displayError, requestError } from '../../lib/requestError'
import { frontendFetch as fetch } from '../../lib/frontendControl'

import type { SemanticExecutionContext } from '../../lib/frontendControl'

import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { createRecordingStatus, superWatchRecordingEndpoint, superWatchRecordingKey } from '../../lib/recordingStatus'
import { guiPanelScopeKey } from '../../lib/guiAutomation'
const guiScope = inject(guiPanelScopeKey, null)
import { isTauri } from '@tauri-apps/api/core'
import { API_BASE, IS_REMOTE } from '../../lib/runtimeEndpoint'
import { pickDirectory } from '../../lib/filePicker'
import { takeGuiDirectory } from '../../lib/guiFileSelection'
import { language } from '../../composables/useLanguage'
import { domainAction, requireDomain, type DomainArgs } from '../../lib/domainActions'
const props = withDefaults(defineProps<{ endpoint?: string; name?: string; channel?: number; disabled?: boolean; getWorkspace?: () => Record<string, unknown> | undefined }>(), {
  endpoint: superWatchRecordingEndpoint, name: 'SuperWatch', channel: 0, disabled: false,
})
const storageKey = `mklink.${props.name.toLowerCase()}.recordDirectory`
const route = (action: string) => `${props.endpoint}/${action}${props.name === 'SuperWatch' ? '' : '?channel=' + props.channel}`
const emit = defineEmits<{ state: [state: string] }>()
const tr = (zh: string, en: string) => language.value === 'en' ? en : zh
const shared = inject(superWatchRecordingKey, null)
const feed = props.name === 'SuperWatch' && props.endpoint === superWatchRecordingEndpoint && shared
  ? shared : createRecordingStatus()
const { status, pollingError } = feed
const picking = ref(false)
const busy = computed(() => picking.value || feed.busy.value)
const directory = ref('')
let projectStorageKey = storageKey
const dialog = ref<HTMLDialogElement>()
const dirs = ref<Array<{ name: string; path: string }>>([]), drives = ref<string[]>([]), parent = ref('')
const error = ref('')
let unsubscribe: (() => void) | undefined, disposed = false, browseGeneration = 0
async function request(path: string, body?: unknown, context?: SemanticExecutionContext) {
  const response = await (context?.fetch || fetch)(`${API_BASE}${path}`, body === undefined ? undefined : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await response.json()
  if (!response.ok) {
    const detail = data.detail
    const message = typeof detail === 'string' ? detail : detail?.message
    throw new Error(requestError(detail ?? message, response.status, props.name))
  }
  return data
}
async function browse(path: string, initial = false) {
  const generation = ++browseGeneration
  try {
    const data = await request(`/api/project-root/browse?path=${encodeURIComponent(path)}${initial ? '&recording=' + props.name.toLowerCase() : ''}`)
    if (generation !== browseGeneration || disposed) return
    if (!data.current) return
    if (initial) {
      projectStorageKey = storageKey + ':' + (data.suggested || data.current)
      const saved = localStorage.getItem(projectStorageKey)
      if (saved && saved !== data.current && saved !== data.suggested) return browse(saved)
    }
    directory.value = initial ? (data.suggested || data.current) : data.current; parent.value = data.parent; dirs.value = data.dirs; drives.value = data.drives
    error.value = ''
  } catch (caught) { error.value = String(caught) }
}
function canPickLocalDirectory() {
  return !IS_REMOTE && (isTauri() || ['127.0.0.1', 'localhost', '[::1]'].includes(window.location.hostname))
}

let pickerRequest: AbortController | undefined
watch(feed.session, () => {
  browseGeneration++
  pickerRequest?.abort()
  dialog.value?.close()
  directory.value = ''
  projectStorageKey = storageKey
  error.value = ''
}, { flush: 'sync' })
async function chooseInLocalBrowser(): Promise<string | null> {
  pickerRequest = new AbortController()
  const response = await fetch(`${API_BASE}/api/recording/choose-directory`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: pickerRequest.signal,
    body: JSON.stringify({ directory: directory.value, language: language.value }),
  })
  // Older backends and headless hosts retain the in-page directory browser.
  if (response.status !== 404 && response.status !== 405) {
    const result = await response.json()
    if (!response.ok) throw new Error(requestError(result.detail, response.status, props.name))
    if (result.status === 'cancelled') return null
    if (result.status === 'selected' && typeof result.path === 'string' && result.path) return result.path
    if (result.status !== 'unavailable') throw new Error(tr('目录选择结果无效', 'Invalid folder picker result'))
  }
  if (!disposed) dialog.value?.showModal()
  return null
}

async function showPicker() {
  if (busy.value) return
  error.value = ''
  if (!canPickLocalDirectory()) {
    dialog.value?.showModal()
    void browse('', true)
    return
  }
  // A semantic GUI action supplies its path only during this click.
  const supplied = takeGuiDirectory()
  const session = feed.session.value
  picking.value = true
  try {
    await browse('', true)
    if (disposed || session !== feed.session.value) return
    const selected = supplied || (isTauri()
      ? await pickDirectory(tr('选择日志保存文件夹', 'Choose a log folder'), directory.value)
      : await chooseInLocalBrowser())
    if (!selected || disposed || session !== feed.session.value) return
    directory.value = selected
    await start()
  } catch (caught) { if (!disposed && session === feed.session.value) error.value = String(caught) }
  finally { picking.value = false; pickerRequest = undefined }
}
async function start(strict: unknown = false, context?: SemanticExecutionContext, requested = directory.value) {
  error.value = ''
  try {
    requireDomain(!props.disabled, 'Recording is unavailable while replaying')
    requireDomain(!status.value.active, 'Recording is already active')
    directory.value = requested
    await feed.perform(() => request(route('start'), { directory: directory.value, ...(props.name === 'SuperWatch' ? { workspace: props.getWorkspace?.() } : { channel: props.channel }) }, context))
    localStorage.setItem(projectStorageKey, directory.value)
    dialog.value?.close()
  } catch (caught) { error.value = String(caught); if (strict === true) throw caught }
}
async function stop(strict: unknown = false, context?: SemanticExecutionContext) {
  error.value = ''
  try { await feed.perform(() => request(route('stop'), {}, context)) }
  catch (caught) { error.value = String(caught); if (strict === true) throw caught }
}
async function convert() {
  error.value = ''
  try { await feed.perform(() => request(route('export'), { path: status.value.path, ...(props.name === 'SuperWatch' ? { workspace: props.getWorkspace?.() } : { channel: props.channel }) })) }
  catch (caught) { error.value = String(caught) }
}
onMounted(() => {
  // Recording status stays on the site and is outside the remote GUI bridge.
  if (!IS_REMOTE) unsubscribe = feed.subscribe(() => request(route('status')))
  watch(status, value => emit('state', value.state), { immediate: true, flush: 'sync' })
})
onUnmounted(() => { disposed = true; pickerRequest?.abort(); unsubscribe?.() })
function catalog() {
  return [
    domainAction('recording.refresh', 'Read backend recording progress'),
    domainAction('recording.start', 'Start recording into a backend-accessible directory', { directory: { type: 'string', maxLength: 4096 } }, ['directory'], 'file'),
    domainAction('recording.stop', 'Stop and finalize the current recording', {}, [], 'file'),
  ]
}
function read() { return { active: status.value.active, state: status.value.state, path: status.value.path, busy: busy.value, error: error.value || pollingError.value || status.value.error, directory: directory.value } }
async function execute(action: string, args: DomainArgs = {}, context?: SemanticExecutionContext) {
  requireDomain(!disposed && !busy.value, 'Recording controls are unavailable or busy')
  if (action === 'recording.refresh') {
    await feed.perform(() => request(route('status'), undefined, context))
    return { ...read(), progress: { ...status.value } }
  }
  if (action === 'recording.start') {
    requireDomain(typeof args.directory === 'string' && args.directory.trim(), 'Recording directory cannot be empty')
    await start(true, context, args.directory)
  } else if (action === 'recording.stop') await stop(true, context)
  else throw new Error(`Unknown recording action: ${action}`)
  return read()
}
defineExpose({ catalog, read, execute })
</script>

<style scoped>
.record-dialog { color: var(--text-primary, #ddd); background: var(--bg-secondary, #1b222c); border: 1px solid var(--border, #465366); border-radius: 8px; width: min(620px, 90vw); padding: 20px; }
.record-dialog::backdrop { background: #0008; }
.record-dialog p { font-size: 12px; opacity: .8; }
.record-dialog button, .record-dialog input { color: inherit; background: transparent; border: 1px solid #465366; border-radius: 4px; padding: 6px 10px; }
.record-path, .record-drives, footer { display: flex; gap: 8px; margin: 10px 0; }
.record-path input { flex: 1; min-width: 0; }
.record-folders { height: 220px; overflow: auto; display: flex; flex-direction: column; gap: 4px; }
.record-folders button { text-align: left; }
footer { justify-content: flex-end; }
.record-error { color: #ff8585; max-width: 320px; font-size: 12px; }
.record-result { font-size: 12px; white-space: nowrap; }
</style>
