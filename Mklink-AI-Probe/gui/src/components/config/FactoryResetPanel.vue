<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { API_BASE } from '../../lib/runtimeEndpoint'
import ConfirmationDialog from '../ConfirmationDialog.vue'

const props = defineProps<{ probeId: string; generation?: number; present: boolean; busy: boolean }>()
interface Status { probe_id: string; uid: string; model: string; supported: boolean; generation: number; phase: number; last_request_id: string }
interface Pending { uid: string; generation: number; request_id: string }
const key = 'mklink.factory-reset.' + props.probeId
const pending = ref<Pending | null>(null)
const confirmation = ref<Status | null>(null)
const loading = ref(false)
const message = ref('')
const resolvedElsewhere = ref(false)
let disposed = false
let timer: ReturnType<typeof setTimeout> | undefined
let attempts = 0
const ready = computed(() => props.present && Number.isInteger(props.generation) && !props.busy)
const scope = computed(() => tr('下载器上的全部文件、目录、隐藏配置、配对凭据和累计烧录次数将被清空。已有加密包将失效。下载器会重启，目标芯片程序保留。此操作无法撤销。',
  'All probe files, folders, settings, pairing keys and usage counters will be erased. Existing encrypted packages will expire. The probe will restart. The target program is preserved. This cannot be undone.'))

try {
  const saved = localStorage.getItem(key)
  if (saved) pending.value = JSON.parse(saved)
} catch { message.value = tr('无法读取上次操作记录。', 'Could not read the previous operation record.') }

watch(() => [props.present, props.generation], () => { confirmation.value = null })
onUnmounted(() => { disposed = true; clearTimeout(timer) })

async function request(action: 'status' | 'submit', fields: Record<string, unknown> = {}): Promise<Status> {
  const response = await frontendFetch(`${API_BASE}/api/probe/factory-reset/${action}`, {
    method: 'POST', signal: AbortSignal.timeout(12000),
    headers: { 'Content-Type': 'application/json', 'X-MKLink-Probe': props.probeId,
      'X-MKLink-Device-Generation': String(props.generation) },
    body: JSON.stringify({ probe_id: props.probeId, ...fields }),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : data.detail?.hint || data.detail?.message || `HTTP ${response.status}`)
  if (data.probe_id !== props.probeId || !/^[0-9A-F]{16}$/.test(data.uid))
    throw new Error(tr('下载器身份未确认，请重新选择。', 'Probe identity could not be confirmed. Select the probe again.'))
  return data
}
function forget() {
  localStorage.removeItem(key)
  pending.value = null
  resolvedElsewhere.value = false
}
async function check(open = false) {
  if (disposed || loading.value || !ready.value) return
  loading.value = true
  const runtimeGeneration = props.generation
  try {
    const status = await request('status')
    if (disposed || !props.present || runtimeGeneration !== props.generation) return
    if (!status.supported) {
      message.value = tr('当前固件不支持恢复出厂。请在「固件升级」中更新普通 V3 或 V4。', 'Update an ordinary V3 or V4 under Firmware update to enable factory reset.')
    } else if (pending.value) {
      const p = pending.value
      if (status.uid !== p.uid) throw new Error(tr('请重新连接发起操作的下载器。', 'Reconnect the probe for the original request.'))
      if (status.phase === 0 && status.generation === p.generation + 1 && status.last_request_id === p.request_id) {
        forget()
        message.value = tr('已核实下载器恢复出厂完成。', 'Factory reset completed and verified.')
      } else {
        resolvedElsewhere.value = status.phase === 0
        message.value = status.phase === 1 ? tr('下载器正在清理，请等待重启。', 'Cleaning up. Waiting for the probe to restart.')
          : tr('已连接原下载器，未查到本次恢复完成的记录。', 'The original probe has no matching completion record.')
      }
    } else if (status.phase !== 0) {
      message.value = tr('下载器正在恢复出厂，请稍后查询。', 'Factory reset in progress. Check again after restart.')
    } else if (open) {
      message.value = ''
      confirmation.value = status
    }
  } catch (error) { if (!disposed) message.value = String(error instanceof Error ? error.message : error) }
  finally { if (!disposed) loading.value = false }
}
function poll() {
  clearTimeout(timer)
  if (disposed || !pending.value || attempts >= 20) return
  timer = setTimeout(async () => { attempts++; await check(); poll() }, 1500)
}
async function answer(confirmed: boolean) {
  const target = confirmation.value
  confirmation.value = null
  if (!confirmed || !target || pending.value || loading.value) return
  if (!ready.value) {
    message.value = tr('下载器忙或连接已改变，请重新核对后确认。', 'Probe busy or connection changed. Review the probe again.')
    return
  }
  loading.value = true
  try {
    const p = { uid: target.uid, generation: target.generation, request_id: crypto.randomUUID().replaceAll('-', '') }
    localStorage.setItem(key, JSON.stringify(p))
    pending.value = p
    message.value = tr('正在等待下载器重启并核对结果。', 'Waiting for the probe to restart and report completion.')
    await request('submit', { ...p, confirm: true })
  } catch (error) {
    if (!disposed) message.value = String(error instanceof Error ? error.message : error)
  } finally {
    if (!disposed) { loading.value = false; attempts = 0; poll() }
  }
}
</script>

<template>
  <details data-testid="factory-reset">
    <summary>{{ tr('恢复出厂设置', 'Factory reset') }}</summary>
    <div class="factory-controls">
      <p>{{ tr('通过本地 USB 清空这台下载器并恢复默认设置。', 'Erase this probe and restore its defaults over local USB.') }}</p>
      <p v-if="!present">{{ tr('请先选择在线的本地 USB 下载器。', 'Select a connected local USB probe first.') }}</p>
      <button v-if="!pending" type="button" class="btn" data-testid="factory-review" :disabled="!ready || loading" @click="check(true)">{{ tr('恢复出厂设置…', 'Factory reset…') }}</button>
      <template v-else>
        <button type="button" class="btn" :disabled="!ready || loading" @click="check()">{{ tr('查询恢复结果', 'Check reset result') }}</button>
        <button v-if="resolvedElsewhere" type="button" class="btn" :disabled="loading" @click="forget(); message = ''">{{ tr('结束本次查询', 'Finish this inquiry') }}</button>
      </template>
      <p v-if="message" role="status">{{ message }}</p>
    </div>
    <Teleport to="body">
      <ConfirmationDialog v-if="confirmation" :title="tr('恢复下载器出厂设置？', 'Factory reset this probe?')"
        :message="`${confirmation.model} · ${confirmation.uid}\n\n${scope}`"
        :accept-label="tr('确认清空这台下载器', 'Erase this probe')" @answer="answer" />
    </Teleport>
  </details>
</template>

<style scoped>
summary { cursor: pointer; font-weight: 600; padding: 14px 0; }
.factory-controls { padding-bottom: 16px; display: grid; gap: 10px; justify-items: start; }
p { margin: 0; overflow-wrap: anywhere; }
</style>
