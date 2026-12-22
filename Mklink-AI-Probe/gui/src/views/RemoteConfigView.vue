<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Cable, RefreshCw, Server } from '@lucide/vue'
import ConfigSectionNav, { type ConfigSection } from '../components/config/ConfigSectionNav.vue'
import ConnectionClockControl from '../components/config/ConnectionClockControl.vue'
import RuntimePanel from '../components/config/RuntimePanel.vue'
import { tr } from '../composables/useLanguage'
import { useMklinkApi } from '../composables/useMklinkApi'
import { frontendFetch } from '../lib/frontendControl'
import { API_BASE, IS_REMOTE } from '../lib/runtimeEndpoint'
import { displayError, requestError } from '../lib/requestError'

const route = useRoute()
const section = ref<ConfigSection>('local')
watch(() => route.query.section, value => { section.value = value === 'runtime' ? 'runtime' : 'local' }, { immediate: true })
const { deviceStatus, refreshStatus } = useMklinkApi()
const clockBusy = ref(false)
const testing = ref(false)
const check = ref('')
const warning = ref('')
const probe = computed(() => deviceStatus.value)
const binding = computed(() => IS_REMOTE && probe.value.connected && probe.value.probe_id
  && probe.value.probe_id !== 'lobby' && Number.isInteger(probe.value.device_generation)
  ? JSON.stringify([probe.value.probe_id, probe.value.device_generation, probe.value.port]) : '')
let revision = 0
function invalidate() {
  revision++
  check.value = warning.value = ''
  testing.value = false
}
watch([binding, section], invalidate, { flush: 'sync' })
watch(clockBusy, value => { if (value) invalidate() })
onUnmounted(invalidate)
if (IS_REMOTE) void refreshStatus()

function hex(id: number) { return '0x' + id.toString(16).toUpperCase().padStart(8, '0') }
async function inspect() {
  if (!binding.value || testing.value || clockBusy.value) return
  invalidate()
  const turn = revision
  const id = probe.value.probe_id
  const generation = probe.value.device_generation
  testing.value = true
  try {
    const result = await frontendFetch(API_BASE + '/api/device/debug-speed')
    if (!result.ok) throw new Error(tr('读取现场接口失败，请刷新。', 'Could not read the active interface. Refresh.'))
    const clock = await result.json()
    if (turn !== revision) return
    if (!clock.connected || clock.device_generation !== generation) throw new Error(tr('现场连接已变化，请重新配对。', 'Connection changed. Pair again.'))
    const mode = clock.clock_deferred ? clock.selected_interface : clock.active_interface
    if (mode !== 'SWD' && mode !== 'JTAG') throw new Error(tr('请先确认现场调试接口。', 'Check the site debug interface first.'))
    const response = await frontendFetch(API_BASE + '/api/probe/probe-presence', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-MKLink-Probe': String(id),
        'X-MKLink-Device-Generation': String(generation) }, body: JSON.stringify({ interface: mode }),
    })
    const value = await response.json()
    if (turn !== revision) return
    if (!response.ok) throw new Error(requestError(value.detail, response.status, mode))
    if (value.ok !== true || value.interface !== mode || typeof value.present !== 'boolean')
      throw new Error(value.message || tr('下载器未确认本次检测结果。', 'Probe did not confirm this check.'))
    if (!value.present || !Number.isInteger(value.idcode) || value.idcode <= 0 || value.idcode >= 0xffffffff) {
      warning.value = tr('未检测到目标回应。请检查目标板供电、共地和调试线，再降低时钟重试。', 'No target response. Check power, common ground and debug wiring, then try a lower clock.')
      return
    }
    const last = Number(probe.value.idcode)
    check.value = mode + ' ID ' + hex(value.idcode) + ' · ' + new Date().toLocaleTimeString()
    if (last && last !== value.idcode || probe.value.target_binding_lost) {
      warning.value = tr('目标与原连接不一致，请现场重新连接并配对。', 'Target changed. Reconnect at the site and pair again.')
    }
    await refreshStatus()
  } catch (err) {
    if (turn === revision) warning.value = displayError(err)
  } finally { if (turn === revision) testing.value = false }
}
</script>

<template>
  <div v-if="IS_REMOTE" class="config-workspace remote-config" data-testid="remote-config">
    <ConfigSectionNav v-model="section" remote />
    <main class="section-content">
      <RuntimePanel v-if="section === 'runtime'" />
      <section v-else class="card field-device">
        <header>
          <h2><Cable :size="19" />{{ tr('现场下载器', 'Site probe') }}</h2>
          <span :class="['badge', binding ? 'badge-ok' : 'badge-err']">{{ binding ? tr('下载器已连接', 'Probe connected') : tr('下载器未连接', 'Probe disconnected') }}</span>
        </header>
        <div class="probe-label">{{ probe.port || '—' }} · {{ probe.probe_id || '—' }}</div>
        <p v-if="!binding" role="alert">{{ tr('请在现场连接下载器并重新开启协助。', 'Connect the probe at the site and start a new session.') }}</p>
        <template v-else>
          <ConnectionClockControl remote :device-connected="probe.connected" :device-generation="probe.device_generation"
            :disabled="testing" @busy="clockBusy = $event" />
          <section class="target-check">
            <div class="actions">
              <button type="button" class="btn btn-primary" data-testid="check-target" :disabled="clockBusy || testing" @click="inspect">
                <RefreshCw :size="15" /> {{ testing ? tr('正在检测…', 'Checking…') : tr('重新检测目标', 'Check target') }}
              </button>
              <span v-if="check" class="reading" role="status">{{ check }}</span>
              <span v-else-if="!testing && !warning">{{ tr('尚未检测目标', 'Target not checked') }}</span>
            </div>
            <p v-if="warning" class="warning" role="alert">{{ warning }}</p>
            <p>{{ tr('检测只读取调试端口 ID，不复位目标。相同 ID 可能来自不同芯片。换板后请重新配对，核对新目标后再写入。', 'Reads the debug port ID without a reset. Different chips may share an ID. Pair again after a board change and confirm the new target before writing.') }}</p>
          </section>
        </template>
        <footer>
          <button class="btn btn-sm" type="button" @click="section = 'runtime'"><Server :size="15" /> {{ tr('后台设置 · 输出电压与电流', 'Backend settings · Voltage and current') }}</button>
        </footer>
      </section>
    </main>
  </div>
</template>

<style scoped>
.remote-config { display:flex; align-items:flex-start; gap:var(--space-lg, 20px); padding: 16px; }
.section-content { display:grid; min-width:0; flex:1; gap:16px; }
.field-device { padding:20px; display:grid; gap:14px; min-width:0; }
header, h2, .actions, button { display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
header { justify-content:space-between; }
h2 { font-size:16px; margin:0; }
p, .probe-label, .actions span { margin:0; color:var(--muted); font-size:13px; line-height:1.65; overflow-wrap:anywhere; }
.probe-label, .actions .reading { font-family:monospace; }
.actions .reading { color:var(--fg); }
.target-check { border-top:1px solid var(--border); padding:16px 0 0; display:grid; gap:12px; }
p.warning { color:var(--warning, #e2aa55); }
@media(max-width:760px){ .remote-config { flex-direction:column; gap:12px; padding:8px; } .section-content { width:100%; } }
</style>
