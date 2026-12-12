<script setup lang="ts">
import { requestError } from '../lib/requestError'
import { onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { selectDownloadProbe } from '../lib/downloadProbe'
import { frontendFetch } from '../lib/frontendControl'
import { API_BASE } from '../lib/runtimeEndpoint'
import { tr } from '../composables/useLanguage'
import ConfirmationDialog from './ConfirmationDialog.vue'

const props = defineProps<{ probeId: string; model: string; busy: boolean }>()
const emit = defineEmits<{ ready: []; blocked: [value: boolean]; working: [value: boolean] }>()
interface Status { probe_id: string; uid?: string; generation?: number; phase?: number; last_request_id?: string; supported: boolean; media_state: number; volume?: string }
interface Attempt { uid: string; generation: number; request_id: string }
const key = 'mklink.work-volume.' + props.probeId
const state = ref<Status>()
const review = ref<Status>()
const pending = ref<Attempt>()
const message = ref('')
const loading = ref(false)
const inactiveRequest = ref(false)
let disposed = false
let timer: ReturnType<typeof setTimeout> | undefined
let checks = 0

async function request(action: 'status' | 'submit', fields = {}): Promise<Status> {
  const headers = await selectDownloadProbe(props.probeId)
  if (disposed || headers['X-MKLink-Probe'] !== props.probeId) throw new Error(tr('请重新选择下载器。', 'Select the probe again.'))
  const response = await frontendFetch(API_BASE + '/api/probe/work-volume/' + action, {
    method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(12000),
    body: JSON.stringify({ probe_id: props.probeId, ...fields }),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(requestError(data.detail, response.status, 'USB'))
  if (data.probe_id !== props.probeId) throw new Error(tr('下载器身份已改变。', 'Probe identity changed.'))
  return data
}
function clearPending() {
  localStorage.removeItem(key)
  pending.value = undefined
  inactiveRequest.value = false
}
async function read(open = false) {
  if (loading.value || disposed) return
  loading.value = true
  try {
    const s = await request('status')
    if (disposed) return
    state.value = s
    emit('blocked', s.media_state === 2 || s.media_state === 3 || s.phase === 1)
    const p = pending.value
    if (p) {
      const matched = s.uid === p.uid && s.generation === p.generation && s.last_request_id === p.request_id
      if (matched && s.phase === 2 && (s.media_state === 0 || s.media_state === 1) && s.volume) {
        clearPending()
        message.value = tr('作业盘已重新连接，可以部署加密包。', 'The prepared volume is mounted. You can deploy encrypted packages.')
        emit('ready')
      } else if (matched && s.phase === 3) {
        message.value = tr('下载器报告介质故障，请检查存储后查询结果。', 'The probe reported a media error. Check storage and query again.')
      } else {
        inactiveRequest.value = s.uid === p.uid && s.generation === p.generation && s.phase === 0 && s.media_state === 2
        message.value = inactiveRequest.value
          ? tr('原下载器尚无本次格式化记录。可重新查询，或结束查询后重新确认。', 'This probe has no record of this request. Check again or finish the inquiry before starting again.')
          : tr('正在核对原下载器的处理结果和 U 盘挂载状态。', 'Checking the original probe and waiting for its volume to mount.')
      }
    } else {
      message.value = ''
      if (open && !props.busy && s.media_state === 2 && s.supported && s.phase === 0 && s.volume && s.uid) review.value = s
    }
  } catch (e) { if (!disposed) message.value = e instanceof Error ? e.message : String(e) }
  finally { if (!disposed) loading.value = false }
}
function poll() {
  clearTimeout(timer)
  if (disposed || !pending.value || checks >= 20) { emit('working', false); return }
  timer = setTimeout(async () => { checks++; await read(); poll() }, 1500)
}
async function answer(yes: boolean) {
  const s = review.value
  review.value = undefined
  if (!yes || !s?.uid || s.generation == null || props.busy || pending.value || loading.value) return
  loading.value = true
  emit('working', true)
  try {
    const p = { uid: s.uid, generation: s.generation, request_id: crypto.randomUUID().replaceAll('-', '') }
    localStorage.setItem(key, JSON.stringify(p))
    pending.value = p
    message.value = tr('正在准备作业盘，请保持 USB 连接。', 'Preparing the volume. Keep USB connected.')
    await request('submit', { ...p, confirm: true })
  } catch (e) { if (!disposed) message.value = e instanceof Error ? e.message : String(e) }
  finally { if (!disposed) { loading.value = false; checks = 0; poll() } }
}
watch(() => props.busy, busy => { if (busy) review.value = undefined })
onMounted(async () => {
  const saved = localStorage.getItem(key)
  if (saved) { try { pending.value = JSON.parse(saved) } catch { localStorage.removeItem(key) } }
  await read()
  if (pending.value) poll()
})
onBeforeUnmount(() => { disposed = true; clearTimeout(timer); emit('blocked', false); emit('working', false) })
</script>

<template>
  <section v-if="state?.media_state === 2 || state?.media_state === 3 || state?.phase === 1 || pending || message" class="work-volume" aria-live="polite">
    <template v-if="state?.media_state === 2 && !pending">
      <strong>{{ tr('旧作业盘需要为加密计数预留空间', 'The existing volume needs space for encrypted job counters') }}</strong>
      <span>{{ tr('普通烧录可以继续。准备加密作业盘只需进行一次。', 'Ordinary programming is available. Prepare this volume once for encrypted jobs.') }}</span>
      <button v-if="state.supported" type="button" class="btn" :disabled="busy || loading || state.phase !== 0 || !state.volume" @click="read(true)">{{ tr('准备加密作业盘…', 'Prepare encrypted job volume…') }}</button>
      <span v-else>{{ tr('请先在后台设置中升级下载器固件，再回到这里准备作业盘。', 'Update the probe firmware in Settings, then return here to prepare the volume.') }}</span>
    </template>
    <span v-if="state?.media_state === 3 || state?.phase === 3">{{ tr('作业盘介质异常，请检查存储。', 'Check the job volume for a storage fault.') }}</span>
    <span v-else-if="state?.phase === 1 && !pending">{{ tr('下载器正在准备作业盘。重新连接后可查询进度。', 'Volume preparation is in progress. Check after the probe reconnects.') }}</span>
    <span v-if="message" role="status">{{ message }}</span>
    <button v-if="pending || message || state?.phase === 1 || state?.media_state === 3 || (state?.media_state === 2 && !state.volume)" type="button" class="btn" :disabled="loading" @click="read()">{{ tr('查询作业盘状态', 'Check volume status') }}</button>
    <button v-if="pending && inactiveRequest" type="button" class="btn" :disabled="loading" @click="clearPending(); message = ''; read()">{{ tr('结束本次查询', 'Finish this inquiry') }}</button>
    <Teleport to="body">
      <ConfirmationDialog v-if="review" :title="tr('格式化这台下载器的作业盘？', 'Format this probe’s job volume?')"
        :message="model + ' · ' + review.uid + ' · ' + review.volume + '\n\n' + tr('此 U 盘上的所有文件、烧录包和盘上配置都会被清除。需要保留的文件请先复制到电脑。下载器保留配对凭据和已有内部授权记录，目标芯片程序不受影响。确认后将重新建卷并重启下载器。', 'All files, packages and settings on this volume will be erased. Copy any files you need to your computer first. The probe retains its pairing and existing internal authorizations. The target program is unaffected. The probe will recreate its volume and restart.')"
        :accept-label="tr('清空文件并准备作业盘', 'Erase files and prepare volume')" @answer="answer" />
    </Teleport>
  </section>
</template>

<style scoped>
.work-volume { display:flex; align-items:center; flex-wrap:wrap; gap:8px 14px; padding:12px 16px; border:1px solid var(--border); border-radius:6px; background:var(--surface); }
.work-volume span { font-size:12px; }
</style>
