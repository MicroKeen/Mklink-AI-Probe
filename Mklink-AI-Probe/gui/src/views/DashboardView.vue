<template>
  <div class="dash-root" :class="{ 'dash-workbench': tab === 'workbench' }">
    <div v-if="frontend.busy.value" class="frontend-operation" role="status">{{ tr('Agent 正在执行操作…', 'Agent operation in progress…') }}</div>
    <div
      class="card"
      :inert="frontend.busy.value"
      :data-frontend-busy="frontend.busy.value || undefined"
      :class="{
        'card-full': tab === 'rtt' || tab === 'superwatch' || tab === 'serial' || tab === 'workbench',
        'card-rtt': tab === 'rtt',
        'card-systemview': tab === 'systemview',
      }"
    >
      <div class="dashboard-nav-row">
        <div ref="tabsBar" class="tabs-bar">
          <button :class="['tab-btn', { active: tab === 'rtt' }]" @click="tab = 'rtt'">RTT View</button>
          <button :class="['tab-btn', { active: tab === 'superwatch' }]" @click="tab = 'superwatch'">SuperWatch</button>
          <button :class="['tab-btn', { active: tab === 'hardfault' }]" @click="tab = 'hardfault'">HardFault</button>
          <button :class="['tab-btn', { active: tab === 'memory' }]" @click="tab = 'memory'">Memory</button>
          <button :disabled="IS_REMOTE" :class="['tab-btn', { active: tab === 'serial' }]" @click="tab = 'serial'">{{ tr('串口助手', 'Serial Assistant') }}</button>
          <button :disabled="IS_REMOTE" :class="['tab-btn', { active: tab === 'modbus' }]" @click="tab = 'modbus'">Modbus</button>
          <button :class="['tab-btn', { active: tab === 'systemview' }]" @click="tab = 'systemview'">RTOS Trace</button>
          <button :class="['tab-btn', { active: tab === 'symbols' }]" @click="tab = 'symbols'">{{ tr('符号表', 'Symbols') }}</button>
          <button :class="['tab-btn', { active: tab === 'workbench' }]" @click="tab = 'workbench'">{{ tr('灵活面板', 'Flexible Panels') }}</button>
        </div>
        <div class="title-right">
          <span v-if="bridgeOwner" class="resource-status-inline">
            <span class="status-dot" :class="bridgeOwner.startsWith('ai:') ? 'dot-ai' : 'dot-user'"></span>
            <span v-if="bridgeOwner.startsWith('ai:')">{{ tr('AI 正在使用设备', 'AI is using the device') }}</span>
            <span v-else>{{ bridgeOwnerLabel }}</span>
          </span>
          <button
            type="button"
            class="device-quick-action"
            :class="{ connected: deviceStatus.connected || deviceStatus.probe_connected }"
            :disabled="IS_REMOTE || connecting || disconnecting"
            :title="deviceStatus.connected ? tr('断开 MKLink 设备', 'Disconnect MKLink device') : tr('使用上次成功配置连接', 'Connect with the last successful settings')"
            data-testid="device-quick-action"
            @click="deviceStatus.connected ? quickDisconnect() : quickConnect()"
          >
            <LoaderCircle v-if="(connecting && !deviceStatus.probe_connected && !deviceStatus.connected) || disconnecting" class="spinning" :size="14" aria-hidden="true" />
            <Unplug v-else-if="deviceStatus.connected" :size="14" aria-hidden="true" />
            <Usb v-else :size="14" aria-hidden="true" />
            <span>{{ deviceStatus.probe_connected || (connecting && deviceStatus.connected) ? tr('已连接', 'Connected') : connecting ? tr('连接中', 'Connecting') : disconnecting ? tr('断开中', 'Disconnecting') : deviceStatus.connected ? tr('断开', 'Disconnect') : tr('连接设备', 'Connect Device') }}</span>
          </button>
          <button
            type="button"
            class="device-quick-action reset-action"
            :disabled="IS_REMOTE || !deviceStatus.connected || connecting || disconnecting || resetting || rebootingProbe"
            :title="tr('重启 MCU', 'Restart MCU')"
            data-testid="mcu-reset-action"
            @click="quickReset"
          >
            <LoaderCircle v-if="resetting" class="spinning" :size="14" aria-hidden="true" />
            <RotateCcw v-else :size="14" aria-hidden="true" />
            <span>{{ resetting ? tr('重启中...', 'Restarting...') : tr('重启 MCU', 'Restart MCU') }}</span>
          </button>
          <button
            type="button"
            class="device-quick-action reset-action"
            :disabled="IS_REMOTE || !deviceStatus.connected || connecting || disconnecting || resetting || rebootingProbe"
            :title="tr('重启 MKLink 探针', 'Reboot MKLink probe')"
            data-testid="reboot-probe"
            @click="quickRebootProbe"
          >
            <LoaderCircle v-if="rebootingProbe" class="spinning" :size="14" aria-hidden="true" />
            <RefreshCw v-else :size="14" aria-hidden="true" />
            <span>{{ rebootingProbe ? tr('重启中...', 'Rebooting...') : tr('重启 MKLink', 'Reboot MKLink') }}</span>
          </button>
          <div v-if="connectionError" class="device-quick-error" role="alert">
            <button
              class="device-quick-error-close"
              type="button"
              :title="tr('关闭错误提示', 'Dismiss error')"
              :aria-label="tr('关闭错误提示', 'Dismiss error')"
              data-testid="dismiss-connection-error"
              @click="clearConnectionError"
            ><X :size="14" aria-hidden="true" /></button>
            <span>{{ connectionError }}</span>
            <div class="device-error-actions">
              <CopyErrorButton :key="connectionError" :message="connectionError" />
              <button class="device-quick-error-config" type="button" @click="goConnect">{{ tr('打开配置', 'Open Config') }}</button>
            </div>
          </div>
        </div>
      </div>

      <RttViewTab :key="'RttViewTab-' + (deviceStatus.device_generation || 0)" v-show="tab === 'rtt'" :active="active && tab === 'rtt'" :device-connected="deviceStatus.connected" />

      <HardFaultTab :key="'HardFaultTab-' + (deviceStatus.device_generation || 0)" v-if="tab === 'hardfault'" :device-connected="deviceStatus.connected" :symbol-loaded="deviceStatus.axf?.loaded === true" />
      <MemoryTab v-show="tab === 'memory'" :visible="active && tab === 'memory'" :device-connected="deviceStatus.connected" />
      <SuperWatchTab ref="superwatchSurface" :key="'SuperWatchTab-' + (deviceStatus.device_generation || 0)" v-show="tab === 'superwatch'" :active="active && tab === 'superwatch'" :device-connected="deviceStatus.connected" :symbol-loaded="deviceStatus.axf?.loaded === true" :symbol-error="symbolError" />
      <WorkbenchTab v-if="workbenchOpened" v-show="tab === 'workbench'" ref="workbenchSurface" :agent-feedback="frontend.feedback.value" :key="'workbench-' + frontend.sessionEpoch.value" :active="active && tab === 'workbench'" :device-connected="deviceStatus.connected" :symbol-loaded="deviceStatus.axf?.loaded === true" :symbol-error="symbolError" @intent="askAgent">
        <template #agent-action>
          <button type="button" class="device-quick-action" aria-haspopup="dialog" :title="frontend.error.value || tr('打开 Agent 协作请求', 'Open Agent request')" @click="askAgent('workbench')"><span class="status-dot" :class="frontend.connected.value ? 'dot-user' : ''"></span>Agent</button>
        </template>
      </WorkbenchTab>
      <SerialMonitorTab :key="'SerialMonitorTab-' + (deviceStatus.disconnect_generation || 0)" v-if="!IS_REMOTE" v-show="tab === 'serial'" />
      <ModbusTab :key="'ModbusTab-' + (deviceStatus.disconnect_generation || 0)" v-if="!IS_REMOTE" v-show="tab === 'modbus'" />
      <SystemViewTab :key="'SystemViewTab-' + (deviceStatus.device_generation || 0)" v-show="tab === 'systemview'" :active="tab === 'systemview'" :device-connected="deviceStatus.connected" />
      <SymbolsTab :key="'SymbolsTab-' + (deviceStatus.device_generation || 0)" v-if="tab === 'symbols'" :device-connected="deviceStatus.connected" :symbol-loaded="deviceStatus.axf?.loaded === true" :symbol-error="symbolError" />
    </div>
    <FrontendIntent :open="intentOpen && tab === 'workbench'" :object-id="intentObject" :object-title="intentTitle" :send="frontend.submitIntent" @close="intentOpen = false" />
  </div>
</template>

<script setup lang="ts">
import CopyErrorButton from '../components/CopyErrorButton.vue'
import { displayError } from '../lib/requestError'
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { LoaderCircle, RefreshCw, RotateCcw, Unplug, Usb, X } from '@lucide/vue'
import { useRoute, useRouter } from 'vue-router'
import { useMklinkApi } from '../composables/useMklinkApi'
import { useResourceStatus } from '../composables/useResourceStatus'
import { useDashboardSetup } from '../composables/useDashboardSetup'
import { useToast } from '../composables/useToast'
import RttViewTab from '../components/dash/RttViewTab.vue'
import HardFaultTab from '../components/dash/HardFaultTab.vue'
import SymbolsTab from '../components/dash/SymbolsTab.vue'
import MemoryTab from '../components/dash/MemoryTab.vue'
import SuperWatchTab from '../components/dash/SuperWatchTab.vue'
import SerialMonitorTab from '../components/dash/SerialMonitorTab.vue'
import ModbusTab from '../components/dash/ModbusTab.vue'
import SystemViewTab from '../components/dash/SystemViewTab.vue'
import { language, tr } from '../composables/useLanguage'
import { IS_REMOTE } from '../lib/runtimeEndpoint'
import WorkbenchTab from '../components/dash/WorkbenchTab.vue'
import FrontendIntent from '../components/dash/FrontendIntent.vue'
import { useFrontendWorkbench } from '../composables/useFrontendWorkbench'
import type { SemanticSurface } from '../lib/frontendControl'

withDefaults(defineProps<{ active?: boolean }>(), { active: true })
const route = useRoute()
const router = useRouter()
const { deviceStatus, resetDevice, rebootProbe } = useMklinkApi()
const symbolError = computed(() => displayError(deviceStatus.value.axf?.error))
const toast = useToast()
const {
  connecting,
  disconnecting,
  connectionError,
  quickConnect,
  quickDisconnect,
  clearConnectionError,
} = useDashboardSetup()
const { refresh: refreshResource, getBridgeOwner } = useResourceStatus()
const dashboardTabs = new Set(['workbench', 'rtt', 'superwatch', 'memory', 'symbols', 'hardfault', 'serial', 'modbus', 'systemview'])
const routeTab = Array.isArray(route.query.tab) ? route.query.tab[0] : route.query.tab
const tab = ref(typeof routeTab === 'string' && dashboardTabs.has(routeTab) && (!IS_REMOTE || !['serial', 'modbus'].includes(routeTab)) ? routeTab : 'rtt')
const workbenchOpened = ref(tab.value === 'workbench')
const tabsBar = ref<HTMLElement | null>(null)
let tabResize: ResizeObserver | undefined
function revealActiveTab() {
  const bar = tabsBar.value
  const active = bar?.querySelector<HTMLElement>('.tab-btn.active')
  if (!bar || !active || bar.scrollWidth <= bar.clientWidth) return
  const bounds = bar.getBoundingClientRect()
  const button = active.getBoundingClientRect()
  if (button.left < bounds.left) bar.scrollLeft += button.left - bounds.left
  else if (button.right > bounds.right) bar.scrollLeft += button.right - bounds.right
}
onMounted(() => {
  revealActiveTab()
  tabResize = new ResizeObserver(revealActiveTab)
  tabResize.observe(tabsBar.value!)
})
onUnmounted(() => tabResize?.disconnect())
watch([tab, language], revealActiveTab, { flush: 'post' })
watch(tab, value => { if (value === 'workbench') workbenchOpened.value = true })
const superwatchSurface = ref<SemanticSurface | null>(null)
const workbenchSurface = ref<InstanceType<typeof WorkbenchTab> | null>(null)
const frontend = useFrontendWorkbench(tab, superwatchSurface, workbenchSurface)
const intentOpen = ref(false), intentObject = ref('workbench'), intentTitle = ref('')
function askAgent(id: string) {
  intentObject.value = id
  intentTitle.value = frontend.entries().find(entry => entry.id === id)?.title || id
  intentOpen.value = true
}
watch(() => route.query.tab, value => {
  if (typeof value === 'string' && dashboardTabs.has(value) && (!IS_REMOTE || !['serial', 'modbus'].includes(value))) tab.value = value
})
watch(tab, value => {
  if (route.query.tab !== value) void router.replace({ query: { ...route.query, tab: value } })
})
const resetting = ref(false)
const rebootingProbe = ref(false)

const bridgeOwner = computed(() => getBridgeOwner())
const bridgeOwnerLabel = computed(() => {
  const owner = bridgeOwner.value
  if (!owner) return ''
  const dashNames: Record<string, string> = {
    'user:dashboard:rtt': 'RTT View',
    'user:dashboard:superwatch': 'SuperWatch',
    'user:dashboard:vofa': 'VOFA+',
    'user:dashboard:systemview': 'RTOS Trace',
  }
  return dashNames[owner] || owner
})

// 周期性刷新资源状态
refreshResource()
const resourceTimer = setInterval(refreshResource, 3000)
onUnmounted(() => clearInterval(resourceTimer))

function goConnect() {
  clearConnectionError()
  router.push({ name: 'config' })
}

async function quickReset() {
  if (!deviceStatus.value.connected || resetting.value || rebootingProbe.value) return
  resetting.value = true
  try {
    await resetDevice()
    toast.success(tr('MCU 已复位', 'MCU reset'))
  } catch (cause) {
    toast.error(tr('MCU 复位失败：', 'Failed to reset MCU: ') + (
      cause instanceof Error ? cause.message : String(cause)
    ))
  } finally {
    resetting.value = false
    await refreshResource()
  }
}

async function quickRebootProbe() {
  if (!deviceStatus.value.connected || resetting.value || rebootingProbe.value) return
  if (!window.confirm(tr(
    '重启 MKLink 探针会中断当前调试和数据流，并释放串口连接。确认继续？',
    'Rebooting the MKLink probe interrupts debugging and data streams and releases the serial connection. Continue?',
  ))) return

  rebootingProbe.value = true
  try {
    await rebootProbe()
    toast.success(tr(
      'MKLink 已重启，请等待探针重新枚举后再连接',
      'MKLink rebooted. Wait for the probe to enumerate before reconnecting.',
    ))
  } catch (cause) {
    toast.error(tr('MKLink 重启失败: ', 'Failed to reboot MKLink: ') + (
      cause instanceof Error ? cause.message : String(cause)
    ))
  } finally {
    rebootingProbe.value = false
    await refreshResource()
  }
}

</script>

<style scoped>
.dash-root {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.card-full {
  flex: 1;
  display: flex;
  flex-direction: column;
  padding-bottom: 0;
  overflow: hidden;
  min-height: 0;
}
.card-full :deep(.waveform-viewer) {
  flex: 1;
  min-height: 0;
}
.card-full :deep(.rtt-view-tab) {
  flex: 1;
  min-height: 0;
  min-width: 0;
}
.card-rtt {
  padding-bottom: 16px;
}
.card-systemview {
  flex: 1 1 auto;
  min-height: 0;
  max-height: 100%;
  overflow-y: auto;
  overflow-x: hidden;
  scrollbar-gutter: stable;
  padding-bottom: 16px;
}
.card-systemview :deep(.sv-tab) {
  height: auto;
  min-height: 0;
}
@media(max-height:540px) {
  .dash-workbench { height:auto; min-height:100%; }
  .dash-workbench .card-full { flex:none; }
  .dash-workbench :deep(.workbench-viewport) { height:max(220px,60dvh); flex:none; }
}
.dashboard-nav-row {
  display: flex;
  align-items: stretch;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--border);
}
.card-full :deep(.serial-assistant) {
  flex: 1;
  min-height: 0;
  min-width: 0;
}
.dashboard-nav-row .tabs-bar {
  overflow-x: auto;
  flex-wrap: nowrap;
  flex: 1 1 0;
  width: 0;
  min-width: 0;
  margin-bottom: 0;
  border-bottom: 0;
}
.dashboard-nav-row .tab-btn { flex: 0 0 auto; white-space: nowrap; }
.title-right {
  position: relative;
  flex: 0 0 auto;
  display: flex; align-items: center; gap: 8px;
  padding: 0 8px;
}
.resource-status-inline {
  display: flex; align-items: center; gap: 6px;
  font-size: 12px; color: var(--muted);
}
.device-quick-action {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 30px;
  padding: 4px 8px;
  border: 1px solid var(--accent-border);
  border-radius: 4px;
  background: var(--accent-bg);
  color: var(--accent);
  cursor: pointer;
  font-size: 12px;
  white-space: nowrap;
}
.device-quick-action.connected { border-color: var(--border); background: transparent; color: var(--muted); }
.device-quick-action:disabled { cursor: wait; opacity: 0.65; }
.reset-action:disabled { cursor: not-allowed; }
.device-quick-error {
  position: absolute;
  z-index: 20;
  top: calc(100% + 6px);
  right: 8px;
  display: grid;
  gap: 6px;
  width: min(390px, calc(100vw - 24px));
  box-sizing: border-box;
  line-height: 1.6;
  overflow-wrap: anywhere;
  user-select: text;
  padding: 9px;
  border: 1px solid var(--danger);
  border-radius: 4px;
  background: var(--surface);
  color: var(--danger);
  font-size: 12px;
  padding-right: 30px;
}
.device-quick-error button { border: 0; background: transparent; color: var(--accent); cursor: pointer; }
.device-quick-error-close { position: absolute; top: 5px; right: 5px; display: inline-flex; padding: 3px; color: var(--muted) !important; }
.device-error-actions { display: flex; gap: 14px; justify-content: flex-end; }
.spinning { animation: device-spin 0.8s linear infinite; }
@keyframes device-spin { to { transform: rotate(360deg); } }
.status-dot {
  width: 8px; height: 8px; border-radius: 50%; display: inline-block;
}
.dot-user { background: var(--success); }
.dot-ai { background: var(--warn); }
.alert-warn { color: var(--warn); padding: 8px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--warn-bg); }
@media (max-width: 900px) {
  .dashboard-nav-row { flex-wrap: wrap; }
  .dashboard-nav-row .tabs-bar { flex-basis: 100%; }
  .title-right { width: 100%; box-sizing: border-box; flex-wrap: wrap; justify-content: flex-end; padding: 6px 4px; border-top: 1px solid var(--border-subtle); }
}
@media (max-width: 520px) {
  .resource-status-inline { display: none; }
}
</style>
