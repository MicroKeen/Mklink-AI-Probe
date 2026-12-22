<template>
  <div class="app-root">
    <RemoteSessionBar v-if="IS_REMOTE" :backend-unavailable="backendState === 'dead'" @ended="endRemoteSession" @paused="relayPaused = $event" />
    <header class="app-header">
      <h1 class="app-title">{{ probeBrand }}</h1>
      <ResponsiveStrip region="navigation" :title="tabs.find(item => item.key === currentTab)?.label || probeBrand">
      <nav class="app-nav">
        <button
          v-for="tab in tabs" :key="tab.key"
          :class="['nav-tab', { active: currentTab === tab.key }]"
          @click="navigate(tab.key)"
        >{{ tab.label }}<span v-if="tab.key === 'remote-service' && assisting" class="assisting"> · {{ tr('协助中', 'Active') }}</span></button>
        <a
          class="external-link"
          data-testid="official-website-link"
          href="https://microkeenai.com/"
          target="_blank"
          rel="noopener noreferrer"
        >{{ tr('官方网站', 'Website') }}</a>
        <details ref="storeMenu" class="store-menu" data-testid="taobao-menu" @keydown.esc="dismissStoreWithKeyboard">
          <summary class="external-link" data-testid="taobao-link">{{ tr('淘宝店铺', 'Stores') }}</summary>
          <div class="store-menu-panel" @click="closeStoreMenu">
            <a
              class="store-menu-item"
              data-testid="official-store-link"
              href="https://item.taobao.com/item.htm?ft=t&id=1020501356342"
              target="_blank"
              rel="noopener noreferrer"
            >{{ tr('官方智沐店铺', 'Official Zhi Mu Store') }}</a>
            <a
              class="store-menu-item"
              data-testid="xianji-store-link"
              href="https://item.taobao.com/item.htm?ft=t&id=1074695414484"
              target="_blank"
              rel="noopener noreferrer"
            >{{ tr('先楫定制店铺', 'Xianji Custom Store') }}</a>
          </div>
        </details>
      </nav>
      </ResponsiveStrip>
      <div class="header-right">
        <DisplayMenu :dashboard="currentTab === 'dashboard'" :tab="route.query?.tab" />
        <label class="theme-setting">
          <span>{{ tr('主题', 'Theme') }}</span>
          <select data-testid="theme-select" :aria-label="tr('界面主题', 'Appearance theme')"
            :value="themePreference" @change="setTheme(($event.target as HTMLSelectElement).value as ThemePreference)">
            <option value="system">{{ tr('跟随系统', 'System') }}</option>
            <option value="light">{{ tr('浅色', 'Light') }}</option>
            <option value="dark">{{ tr('暗黑', 'Dark') }}</option>
          </select>
        </label>
        <button
          class="language-toggle"
          type="button"
          data-testid="global-language-toggle"
          :title="tr('切换到 English', 'Switch to Chinese')"
          :aria-label="tr('切换到 English', 'Switch to Chinese')"
          @click="toggleLanguage"
        >
          <Languages :size="15" aria-hidden="true" />
          <span>{{ language === 'zh' ? 'EN' : '中文' }}</span>
        </button>
        <StatusBar v-if="!IS_REMOTE || (!remoteEnded && backendState === 'alive')" />
      </div>
    </header>
    <AppUpdateBanner
      v-if="!IS_REMOTE && !updateDismissed"
      :state="updateState"
      :version="updateVersion"
      :progress="updateProgress"
      :error="updateError"
      :blocked="updateBlocked"
      :firmware-busy="firmwareBusy"
      :firmware-pending="hasNewerProbeFirmware(deviceStatus.firmware_update)"
      @install="installAndRelaunch"
      @cancel="cancelQueuedInstall"
      @retry="retryUpdate"
      @dismiss="updateDismissed = true"
    />
    <!-- A remote health request may return 410 before the normal stop notice
         reaches the dashboard. Its session bar owns connection feedback. -->
    <div v-if="!IS_REMOTE && initialBackendReady && backendState === 'dead'" class="backend-interrupted alert-error" data-testid="backend-interrupted" role="alert">
      <div>
        <strong>{{ recoveryTitle }}</strong>
        <p>{{ tr('页面保留的是此前的数据，当前未确认实时状态。', 'The page retains previous data; live status is currently unconfirmed.') }}</p>
        <p v-if="!isTauri">{{ recoveryHint }}</p>
      </div>
      <button class="btn" data-testid="backend-recheck" @click="refreshHealth">{{ tr('重新检查', 'Check Again') }}</button>
    </div>
    <FirmwareCompatibilityBanner v-if="backendState === 'alive' && deviceStatus.connected"
      :compatibility="deviceStatus.firmware_compatibility" />
    <FirmwareUpdatePrompt v-if="!IS_REMOTE"
      :deferred="clientPending || clientInstalling || firmwareBusy"
      :notice="backendState === 'alive' && deviceStatus.connected ? deviceStatus.firmware_update : null"
      :on-firmware-page="currentTab === 'config' && route.query?.section === 'firmware'"
      @open-firmware="router.push({ name: 'config', query: { section: 'firmware' } })" />
    <div class="app-main" :inert="IS_REMOTE && (remoteEnded || relayPaused || backendState !== 'alive')">
      <DashboardView v-if="initialBackendReady && dashboardVisited" v-show="currentTab === 'dashboard'" :active="currentTab === 'dashboard'" />
      <router-view v-if="initialBackendReady" v-slot="{ Component, route: viewRoute }">
        <!-- Firmware selection keeps its pending result visible while a probe
             switch still invalidates both cached target download forms. -->
        <component :is="Component" v-if="viewRoute.name === 'config'" :key="viewRoute.path" />
        <!-- Override the shared v-if branch key so cached flash pages stay distinct. -->
        <KeepAlive :include="assisting ? 'SiteAgentView' : []">
          <component :is="Component" v-if="viewRoute.name === 'remote-service'" @assisting="assisting = $event" />
        </KeepAlive>
        <KeepAlive :key="downloadViewKey" include="OnlineFlashView,OfflineFlashView">
          <component :is="Component" v-if="viewRoute.name !== 'dashboard' && viewRoute.name !== 'config' && viewRoute.name !== 'remote-service'" :key="viewRoute.path" />
        </KeepAlive>
      </router-view>
      <div v-else-if="remoteEnded" class="backend-starting">{{ tr('本次协助已结束。', 'This session has ended.') }}</div>
      <div v-else-if="IS_REMOTE" class="backend-starting" role="status">{{ tr('正在等待远程仪表盘数据…', 'Waiting for remote dashboard data…') }}</div>
      <div v-else-if="backendState === 'starting'" class="backend-starting" data-testid="backend-starting" role="status">
        {{ tr('正在启动本地服务…', 'Starting local service…') }}
      </div>
      <div v-else class="backend-recovery" role="alert">
        <div>
          <strong>{{ recoveryTitle }}</strong>
          <p v-if="!isTauri">{{ recoveryHint }}</p>
          <p v-if="isTauri && backendStartupError" data-testid="backend-startup-error">{{ backendStartupError }}</p>
        </div>
        <button v-if="isTauri" data-testid="backend-restart" @click="restart">{{ tr('重启服务', 'Restart Service') }}</button>
        <button v-else data-testid="backend-recheck" @click="refreshHealth">{{ tr('重新检查', 'Check Again') }}</button>
      </div>
    </div>
    <footer class="app-footer">
      <span v-if="sharedRuntime" data-testid="shared-runtime-status"
        :title="tr('还有其他客户端时后台继续运行；全部退出且无在途任务后约5秒自动停止采集并释放下载器。', 'The backend stays alive for other clients. About 5 seconds after all clients leave and pending work completes, it stops capture and releases the probe.')">
        {{ IS_REMOTE ? tr('远程会话 · 固定目标 · 不回退本地', 'Remote session · Fixed target · No local fallback') : tr('共享后台 · CDC · GUI / AI 共用连接', 'Shared backend · CDC · GUI / AI connection') }}
      </span>
      <VersionHistoryPopover :version="appVersion" />
    </footer>
    <ToastContainer />
  </div>
</template>

<script setup lang="ts">
import { nextTick, computed, defineAsyncComponent, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { Languages } from '@lucide/vue'
import { IS_REMOTE } from './lib/runtimeEndpoint'
import { remoteTabs } from './lib/remoteTabs'
import { useDownloadViewKey } from './lib/downloadProbe'
import RemoteSessionBar from './components/RemoteSessionBar.vue'
import DisplayMenu from './components/DisplayMenu.vue'
import ResponsiveStrip from './components/ResponsiveStrip.vue'
import { useDisplayLayout } from './composables/useDisplayLayout'
import './assets/display.css'
import StatusBar from './components/StatusBar.vue'
import ToastContainer from './components/ToastContainer.vue'
import AppUpdateBanner from './components/AppUpdateBanner.vue'
import FirmwareCompatibilityBanner from './components/FirmwareCompatibilityBanner.vue'
import FirmwareUpdatePrompt from './components/FirmwareUpdatePrompt.vue'
import VersionHistoryPopover from './components/VersionHistoryPopover.vue'
import { useMklinkApi } from './composables/useMklinkApi'
import { useBackendHealth } from './composables/useBackendHealth'
import { useAppUpdater } from './composables/useAppUpdater'
import { language, toggleLanguage, tr } from './composables/useLanguage'
import { themePreference, setTheme, type ThemePreference } from './composables/useTheme'
import { startBrowserSessionLease } from './lib/browserSessionLease'
import { startSharedRuntimeView } from './lib/sharedRuntimeView'
import { createGuiAutomation } from './lib/guiAutomation'
import { hasNewerProbeFirmware, updateCoordinationKey } from './lib/updateCoordination'

useDisplayLayout()
const router = useRouter()
// Stream viewers use persistent DOM references while sampling in the background.
// Keep the dashboard attached (hidden) rather than detaching it with KeepAlive.
const DashboardView = defineAsyncComponent(() => import('./views/DashboardView.vue'))
const route = useRoute()
const assisting = ref(false)
const relayPaused = ref(false)
const { startStatusPolling, stopStatusPolling, deviceStatus, restoreSymbolTracking } = useMklinkApi()
const downloadViewKey = useDownloadViewKey(computed(() => deviceStatus.value.device_generation))
const { backendState, sharedRuntime, authenticationRequired, backendStartupError, startHealthPolling, stopHealthPolling, restart, refreshHealth, isTauri } = useBackendHealth()
const probeBrand = computed(() => backendState.value === 'alive'
  && deviceStatus.value.connected && deviceStatus.value.probe_product === 'HPMLINK' ? 'HPMLINK' : 'MKLink')
const recoveryTitle = computed(() => authenticationRequired.value
  ? tr('当前页面授权已失效', 'This page is no longer authorized')
  : tr('无法连接本地服务', 'Cannot reach the local service'))
const recoveryHint = computed(() => authenticationRequired.value
  ? tr('请重新运行 mklink gui --probe <下载器 ID 或别名>，使用新链接打开对应下载器。', 'Run mklink gui --probe <probe ID or alias> again and open the new link for that probe.')
  : tr('连接恢复后会自动更新；若后台已退出，请重新运行 mklink gui --probe <下载器 ID 或别名>。', 'Updates resume when the connection returns. If the backend has exited, run mklink gui --probe <probe ID or alias> again.'))
const firmwareBusy = ref(false)
const {
  state: updateState,
  version: updateVersion,
  progress: updateProgress,
  error: updateError,
  blocked: updateBlocked,
  checkForUpdates,
  installAndRelaunch,
  cancelQueuedInstall,
  retry: retryUpdate,
} = useAppUpdater(() => !firmwareBusy.value)
const initialBackendReady = ref(false)
const remoteEnded = ref(false)
const updateDismissed = ref(false)
const clientInstalling = computed(() => ['waiting', 'installing', 'restart-required'].includes(updateState.value))
const clientPending = computed(() => !updateDismissed.value && ['checking', 'available', 'downloading', 'ready'].includes(updateState.value))
provide(updateCoordinationKey, { clientPending, clientInstalling, firmwareBusy })
let statusPollingStarted = false
let stopWindowLease: () => void = () => undefined
let windowLeaseMode: boolean | undefined
function endRemoteSession() {
  remoteEnded.value = true
  if (statusPollingStarted) stopStatusPolling()
  statusPollingStarted = false
  stopHealthPolling()
  stopWindowLease()
}
const guiAutomation = createGuiAutomation(router, () => ({
  backend: backendState.value, connected: deviceStatus.value.connected,
  probe_id: deviceStatus.value.probe_id, device_generation: deviceStatus.value.device_generation,
  kind: isTauri ? 'desktop' : 'web', version: __APP_VERSION__,
}))
watch(() => backendState.value === 'alive' ? sharedRuntime?.value === true : undefined, shared => {
  if (shared === undefined || shared === windowLeaseMode) return
  stopWindowLease()
  windowLeaseMode = shared
  stopWindowLease = shared || IS_REMOTE ? startSharedRuntimeView(async tab => {
    await router.push({ name: 'dashboard', query: { tab } })
    await nextTick()
    if (router.currentRoute.value.name !== 'dashboard' || router.currentRoute.value.query.tab !== tab) throw new Error('Navigation was not applied')
  }, guiAutomation.execute) : startBrowserSessionLease(!isTauri)
}, { immediate: true })
const appVersion = __APP_VERSION__

const currentTab = computed(() => route.name as string)
const dashboardVisited = ref(false)
watch(currentTab, name => { if (name === 'dashboard') dashboardVisited.value = true }, { immediate: true })

const tabs = computed(() => [
  { key: 'config', label: tr('配置', 'Config') },
  { key: 'dashboard', label: tr('仪表盘', 'Dashboard') },
  { key: 'online-flash', label: tr('在线烧录', 'Online Flash') },
  { key: 'offline-flash', label: tr('脱机烧录', 'Offline Flash') },
  { key: 'remote-service', label: tr('远程协助', 'Remote Assistance') },
].filter(tab => !IS_REMOTE || remoteTabs.has(tab.key)))

function navigate(key: string) {
  router.push({ name: key })
}

watch(backendState, state => {
  if (state !== 'alive' || initialBackendReady.value) return
  initialBackendReady.value = true
  if (!statusPollingStarted) {
    statusPollingStarted = true
    startStatusPolling(3000)
  }
}, { immediate: true })

const storeMenu = ref<HTMLDetailsElement | null>(null)
function closeStoreMenu() {
  if (storeMenu.value?.open) storeMenu.value.open = false
}
function closeStoreFromOutside(event: Event) {
  if (storeMenu.value?.open && !event.composedPath().includes(storeMenu.value)) closeStoreMenu()
}
function dismissStoreWithKeyboard(event: KeyboardEvent) {
  if (!storeMenu.value?.open) return
  event.preventDefault()
  closeStoreMenu()
  storeMenu.value.querySelector('summary')?.focus()
}

onMounted(() => {
  if (!isTauri) void restoreSymbolTracking()
  document.addEventListener('click', closeStoreFromOutside, true)
  document.addEventListener('focusin', closeStoreFromOutside, true)
  startHealthPolling(5000)
  void checkForUpdates()
})
onUnmounted(() => {
  cancelQueuedInstall()
  document.removeEventListener('click', closeStoreFromOutside, true)
  document.removeEventListener('focusin', closeStoreFromOutside, true)
  if (statusPollingStarted) stopStatusPolling()
  stopHealthPolling()
  stopWindowLease()
})
</script>

<style>
:root {
  --bg:      #f5f4ed;
  --surface: #faf9f5;
  --fg:      #141413;
  --muted:   #5e5d59;
  --dim:     #87867f;
  --border:  #e8e6dc;
  --border-subtle: #f0eee6;
  --accent:  #c96442;
  --accent-light: #d97757;
  --info:    #3898ec;
  --danger:  #b53333;
  --warn:    #b58a1b;
  --success: #2d6a4f;
  --font-body: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC', system-ui, sans-serif;
  --font-mono: Consolas, 'JetBrains Mono', ui-monospace, Menlo, monospace;
  --radius: 6px;
}
* { margin: 0; padding: 0; box-sizing: border-box; }
button, input, select, textarea { font-family: inherit; }
body {
  background: var(--bg);
  color: var(--fg);
  font-family: var(--font-body);
  font-size: 14px;
  line-height: 1.5;
}
.app-root {
  height: var(--app-height, 100dvh);
  display: flex;
  flex-direction: column;
}
.app-header {
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  /* Keep the available navigation width monotonic across window sizes. */
  padding: 0 clamp(8px, 5vw - 40px, 20px);
  display: flex;
  align-items: center;
  gap: clamp(8px, 4vw - 30px, 16px);
  flex-shrink: 0;
  height: 56px;
}
.app-title {
  font-size: 17px;
  font-weight: 600;
  color: var(--accent);
  letter-spacing: 0;
  white-space: nowrap;
}
.app-nav {
  display: flex;
  gap: 2px;
}
.nav-tab, .external-link {
  height: 44px;
  font-family: var(--font-body);
  font-size: 13px;
  font-weight: 500;
  line-height: 1.5;
}
.nav-tab {
  background: none;
  border: none;
  padding: 10px 14px;
  color: var(--muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  transition: color .15s, background-color .15s, border-color .15s;
  white-space: nowrap;
}
.nav-tab:hover { color: var(--fg); border-bottom-color: var(--border); }
.nav-tab.active {
  background: var(--accent-bg);
  border-radius: 7px 7px 0 0;
  color: var(--accent);
  border-bottom-color: var(--accent);
  font-weight: 600;
}
.header-right {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}
.external-link {
  display: inline-flex;
  align-items: center;
  padding: 0 10px;
  color: var(--muted);
  text-decoration: none;
  white-space: nowrap;
  border-bottom: 2px solid transparent;
}
.store-menu {
  position: relative;
}
.store-menu > summary {
  list-style: none;
  cursor: pointer;
}
.store-menu > summary::-webkit-details-marker { display: none; }
.store-menu-panel {
  position: fixed;
  z-index: 30;
  top: 44px;
  right: auto;
  display: grid;
  min-width: 190px;
  padding: 4px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
  box-shadow: 0 8px 20px rgba(20, 20, 19, 0.12);
}
.store-menu-item {
  display: block;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  background: transparent;
  color: var(--fg);
  font: inherit;
  font-size: 12px;
  text-align: left;
  text-decoration: none;
  white-space: nowrap;
}
.store-menu-item:hover { background: var(--border-subtle); color: var(--accent); }
.store-menu-pending,
.store-menu-pending:hover { color: var(--dim); cursor: not-allowed; }
.external-link:hover { color: var(--accent); border-bottom-color: var(--border); }
.language-toggle {
  height: 28px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0 9px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
  color: var(--muted);
  font: 500 11px/1 var(--font-body);
  cursor: pointer;
  white-space: nowrap;
}
.language-toggle:hover { color: var(--accent); border-color: var(--accent); }
.app-main {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 20px;
}
.backend-starting {
  height: 100%;
  display: grid;
  place-items: center;
  color: var(--muted);
  font-size: 13px;
}
.backend-recovery {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--danger);
}
.backend-interrupted {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 20px;
  flex-shrink: 0;
  font-size: 13px;
}
.backend-recovery button {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
  color: var(--fg);
  padding: 6px 12px;
  cursor: pointer;
}
.app-footer {
  flex: 0 0 28px;
  min-height: 28px;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: 0 12px;
  border-top: 1px solid var(--border-subtle);
  background: var(--surface);
  color: var(--dim);
  font-family: var(--font-mono);
  font-size: 10px;
}

/* ---- shared components ---- */
.badge {
  font-size: 11px;
  font-weight: 500;
  padding: 3px 10px;
  border-radius: 100px;
  letter-spacing: 0.02em;
  display: inline-block;
}
.badge-ok    { background: var(--success-bg); color: var(--success); }
.badge-warn  { background: var(--warn-bg); color: var(--warn); }
.badge-info  { background: var(--info-bg); color: var(--info); }
.badge-err   { background: var(--danger-bg); color: var(--danger); }
.badge-accent { background: var(--accent-bg); color: var(--accent); font-weight: 600; }

.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: 20px 24px;
}
.card + .card { margin-top: 16px; }
.card-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg);
}

.form-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.form-label {
  width: 100px;
  flex-shrink: 0;
  font-size: 13px;
  color: var(--muted);
  text-align: right;
}
.form-input, .form-select {
  flex: 1;
  min-width: 0;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--input-bg, #fff);
  font-size: 13px;
  color: var(--fg);
  font-family: var(--font-body);
  outline: none;
  transition: border-color 0.15s;
}
.form-input:focus, .form-select:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-bg); }
.form-select { cursor: pointer; }

.btn {
  height: 34px;
  padding: 0 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
  font-size: 12px;
  font-weight: 500;
  color: var(--fg);
  cursor: pointer;
  transition: color .15s, background-color .15s, border-color .15s;
  font-family: var(--font-body);
  white-space: nowrap;
}
.btn:hover { border-color: var(--accent); color: var(--accent); }
.btn:disabled { opacity: 0.4; cursor: not-allowed; }
.btn-primary {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
}
.btn-primary:hover { background: var(--accent-light); color: #fff; }
.btn-danger { color: var(--danger); border-color: var(--danger); }
.btn-danger:hover { background: var(--danger); color: #fff; }
.btn-sm { height: 30px; padding: 0 10px; font-size: 11px; }

.btn-group { display: flex; flex-wrap: wrap; gap: 8px; }

.alert {
  padding: 10px 14px;
  border-radius: var(--radius);
  font-size: 13px;
  margin-bottom: 12px;
}
.alert-success { background: var(--success-bg); color: var(--success); }
.alert-warn    { background: var(--warn-bg); color: var(--warn); }
.alert-error   { background: var(--danger-bg); color: var(--danger); }
.alert-info    { background: var(--info-bg); color: var(--info); }

.grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
@media (max-width: 900px) { .grid-2 { grid-template-columns: 1fr; } }

.desc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.desc-table th {
  text-align: left;
  font-weight: 500;
  color: var(--muted);
  padding: 6px 12px;
  background: var(--bg);
  border: 1px solid var(--border);
}
.desc-table td {
  padding: 6px 12px;
  border: 1px solid var(--border);
  color: var(--fg);
  font-family: var(--font-mono);
  font-size: 12px;
  word-break: break-all;
}

.tabs-bar {
  display: flex;
  gap: 0;
  border-bottom: 1px solid var(--border);
  margin-bottom: 16px;
  overflow-x: auto;
  scrollbar-width: thin;
}
.tab-btn {
  flex: 0 0 auto;
  background: none;
  border: none;
  padding: 8px 18px;
  font-size: 13px;
  color: var(--muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  transition: color .15s, background-color .15s, border-color .15s;
  font-family: var(--font-body);
  white-space: nowrap;
}
.tab-btn:hover { color: var(--fg); }
.tab-btn.active { color: var(--accent); border-bottom-color: var(--accent); font-weight: 600; }

pre.log-box {
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 12px 16px;
  border-radius: var(--radius);
  font-family: var(--font-mono);
  font-size: 12px;
  max-height: 400px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
  line-height: 1.6;
}
@media (max-width: 600px) {
  .app-main { padding: 12px; }
  .card { padding: 14px; }
  .form-row { flex-wrap: wrap; }
  .form-label { width: 100%; text-align: left; }
  .app-footer { flex-wrap: wrap; gap: 2px 10px; height: auto; font-size: 9px; }
}
</style>
