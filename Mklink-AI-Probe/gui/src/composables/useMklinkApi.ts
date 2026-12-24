import { frontendFetch as fetch } from '../lib/frontendControl'
import type { SemanticExecutionContext } from '../lib/frontendControl'
import { navigateToRuntime } from '../lib/runtimeNavigation'
import { requestError } from '../lib/requestError'
import { ref, readonly } from 'vue'
import { useToast } from './useToast'
import { tr } from './useLanguage'
import { switchWatchProfile } from './useWatchProfile'
import { recordStatusFailure, recordStatusRestored } from '../lib/connectionDiagnostics'
import type {
  PortInfo,
  McuProfile,
  ProjectConfig,
  ProjectInfo,
  RttConfig,
  ConfigStatus,
  DeviceStatus,
  MicrokeenInfo,
  ConnectRequest,
  FlashRequest,
  ProjectHistory,
  ProbeFirmwareCheck,
  ProbeFirmwareDownload,
  ProbeFirmwareUpgrade,
  RttFindResponse,
  RttWriteResponse,
  FileSourceKind,
  UploadedFileSource,
} from '../types/mklink'
import { toHexPayload } from '../lib/rttTransmit'
import { isSameFileSourcePath, type RttEncoding } from '../lib/desktopSettings'
import { applyRebuiltRtt, publishActiveSymbols } from '../lib/activeSymbolSource'
import { API_BASE, IS_REMOTE } from '../lib/runtimeEndpoint'
import { sharedRuntime } from './useBackendHealth'
import { restoreSymbolSource, trackSymbolSource, trackedSymbolPath } from '../lib/trackedSymbolSource'
import { resetDeviceSymbolCatalog } from './useSymbolCatalog'

async function apiRequest<T>(path: string, options?: RequestInit, context?: SemanticExecutionContext): Promise<T> {
  const headers = new Headers(options?.headers)
  if (!(options?.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const res = await (context?.fetch || fetch)(`${API_BASE}${path}`, {
    ...options,
    headers,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => null)
    const msg = requestError(err?.detail ?? err, res.status, path)
    throw Object.assign(new Error(msg), { status: res.status, detail: err?.detail })
  }
  return res.json()
}

const deviceStatus = ref<DeviceStatus>({
  connected: false,
  state: 'disconnected',
  mcu: null,
  idcode: null,
  port: null,
  axf: { loaded: false },
})

let statusInterval: ReturnType<typeof setInterval> | null = null
let statusRequest = 0

export function useMklinkApi(context?: SemanticExecutionContext) {
  const api = <T>(path: string, options?: RequestInit) => apiRequest<T>(path, options, context)
  async function exclusiveJob(action: string, args: object = {}) {
    interface Job { job_id: string; state: string; result: unknown; error?: string }
    const requestId = crypto.randomUUID()
    let job: Job
    try {
      job = await api<Job>('/api/runtime/jobs/', { method: 'POST', body: JSON.stringify({
        action, arguments: args, request_id: requestId, confirm: true,
      }) })
      while (job.state === 'running') {
        await new Promise(resolve => setTimeout(resolve, 300))
        job = await api<Job>(`/api/runtime/jobs/${job.job_id}`)
      }
    } catch (error) {
      throw new Error(`${String(error)} · Request ${requestId}. Check backend jobs before starting again.`)
    }
    if (job.state !== 'succeeded') throw new Error(`${job.state}: ${requestError(job.error || job.result, 0, action)} · ${job.job_id}`)
    return job.result
  }
  async function listPorts(): Promise<PortInfo[]> {
    return api('/api/ports')
  }

  async function listUartPorts(): Promise<PortInfo[]> {
    return api('/api/ports/uart')
  }

  async function discoverPort(): Promise<{ port: string | null }> {
    return api('/api/ports/discover')
  }

  async function getProfiles(): Promise<McuProfile[]> {
    return api('/api/profiles')
  }

  async function getConfig(): Promise<ProjectConfig> {
    return api('/api/config')
  }

  async function updateConfig(config: ProjectConfig): Promise<ProjectConfig> {
    return api('/api/config', {
      method: 'PUT',
      body: JSON.stringify(config),
    })
  }

  async function uploadFileSource(
    kind: FileSourceKind,
    file: File,
    track = true,
  ): Promise<UploadedFileSource> {
    const body = new FormData()
    body.append('file', file)
    const uploaded = await api<UploadedFileSource>(`/api/files/${kind}`, { method: 'POST', body })
    if (kind === 'symbol' && track) trackUploadedSymbol(file, uploaded)
    return uploaded
  }

  function trackUploadedSymbol(file: File, uploaded: UploadedFileSource) {
    trackSymbolSource(file, uploaded, symbolTrackingActions)
    if (!trackedSymbolPath.value && uploaded.source_kind !== 'local') {
      useToast().info(tr('当前浏览器只提供文件快照。要自动发现重新编译，请在“配置 → 文件来源”输入后台可访问的原文件路径。', 'This browser provided a snapshot. For automatic rebuild detection, enter the original file path accessible to the backend in Configuration → File Sources.'))
    }
  }

  const symbolTrackingActions: Parameters<typeof trackSymbolSource>[2] = {
    upload: (next, operation) => {
      const data = new FormData()
      data.append('file', next)
      return apiRequest<UploadedFileSource>('/api/files/symbol', { method: 'POST', body: data }, operation)
    },
    async automatic(path, sha256) {
      const state = await apiRequest<{ axf_path: string; stale: boolean; auto_reload_ready: boolean; fingerprint: { sha256: string } }>('/api/symbols/status')
      if (!isSameFileSourcePath(path, state.axf_path) || state.stale) return 'wait'
      if (state.fingerprint.sha256 === sha256) return 'synced'
      return state.auto_reload_ready ? 'ready' : 'wait'
    },
    reload: async (path, expectedPath, operation, scope = 'symbols') => {
      const reload = () => apiRequest<{ state?: string; rtt_addr?: string }>(`/api/symbols/reload-sources?${new URLSearchParams({ source_path: path, expected_axf: expectedPath, scope })}`, { method: 'POST' }, operation)
      return scope === 'rtt' ? reload() : switchWatchProfile(reload)
    },
  }

  async function getConfigStatus(): Promise<ConfigStatus> {
    return api('/api/config/status')
  }

  async function getProjectInfo(): Promise<ProjectInfo> {
    return api('/api/project')
  }

  async function getRttConfig(): Promise<RttConfig> {
    return api('/api/rtt-config')
  }

  async function updateRttConfig(config: RttConfig): Promise<RttConfig> {
    return api('/api/rtt-config', {
      method: 'PUT',
      body: JSON.stringify(config),
    })
  }

  async function getMicrokeenInfo(): Promise<MicrokeenInfo> {
    return api('/api/microkeen')
  }

  function bindProbe(probe: string) {
    return api<{ probe_id: string; device_generation: number }>('/api/runtime/select', {
      method: 'POST', body: JSON.stringify({ probe }),
    })
  }

  async function firmwareProbeHeaders(port?: string): Promise<Record<string, string>> {
    if (!sharedRuntime.value) return {}
    const presence = await api<{
      probe_id: string
      probes: { probe_id: string; port: string }[]
    }>('/api/runtime/control/status')
    // A saved config port is not a user selection. Keep a present binding;
    // after unplug/replacement, an explicit firmware action may select the
    // unique current probe, without opening a target/debug connection.
    const probes = presence.probes
    const selected = port
      ? probes.find(probe => probe.port.toLowerCase() === port.toLowerCase())
      : probes.find(probe => probe.probe_id === presence.probe_id)
        || (probes.length === 1 ? probes[0] : undefined)
    if (!selected) throw new Error(port
      ? tr('所选下载器已离线，请在本地设备页重新选择。', 'The selected probe is offline. Select it again in Local Device.')
      : probes.length
        ? tr('检测到多个下载器，请先在本地设备页选择要升级的下载器。', 'Multiple probes found. Select the probe in Local Device first.')
        : tr('未检测到下载器，请连接 USB 后重试。', 'No probe found. Connect USB and try again.'))
    const selection = await bindProbe(selected.probe_id)
    return {
      'X-MKLink-Probe': selection.probe_id,
      'X-MKLink-Device-Generation': String(selection.device_generation),
    }
  }

  async function probeFirmwareCheck(port?: string): Promise<ProbeFirmwareCheck> {
    const headers = await firmwareProbeHeaders(port)
    return api<ProbeFirmwareCheck>('/api/probe/firmware-check', { headers })
  }

  async function upgradeProbeFirmware(confirm = false, port?: string): Promise<ProbeFirmwareUpgrade> {
    const headers = confirm ? await firmwareProbeHeaders(port) : {}
    return api<ProbeFirmwareUpgrade>('/api/probe/firmware-upgrade', {
      method: 'POST',
      headers,
      // The FastAPI endpoint declares a scalar bool body, so the wire format
      // must be JSON true/false rather than an object wrapper.
      body: JSON.stringify(confirm),
    })
  }

  async function downloadProbeFirmware(
    model: 'V2' | 'V3' | 'V4',
    family: 'microlink' | 'hpmlink' = 'microlink',
  ): Promise<ProbeFirmwareDownload> {
    const query = new URLSearchParams({ model, family })
    const res = await fetch(`${API_BASE}/api/probe/firmware-download?${query.toString()}`)
    if (!res.ok) {
      const error = await res.json().catch(() => null)
      throw new Error(requestError(error?.detail, res.status, 'MKLink'))
    }
    const filename = res.headers.get('X-MKLink-Firmware-Name')
      || /filename="([^"]+)"/i.exec(res.headers.get('Content-Disposition') || '')?.[1]
    // Never save opaque firmware under a guessed model-only name or format.
    // The backend resolves the latest version and supplies its exact filename.
    if (!filename) throw new Error(tr('下载响应缺少固件文件名，请重启更新后的应用再试。', 'The download response has no firmware filename. Restart the updated app and try again.'))
    const prefix = family === 'hpmlink' ? 'HPMLink' : 'MicroLink'
    const extension = model === 'V2' ? 'rbl' : 'uf2'
    if (!new RegExp(`^${prefix}_${model}\\.\\d+\\.\\d+\\.${extension}$`, 'i').test(filename)) {
      throw new Error(tr('下载响应的固件名称或格式与所选型号不匹配。', 'The firmware filename or format does not match the selected probe.'))
    }
    return {
      blob: await res.blob(),
      filename,
      version: res.headers.get('X-MKLink-Firmware-Version') || '',
      source: (res.headers.get('X-MKLink-Firmware-Source') || 'github') as ProbeFirmwareDownload['source'],
      family: (res.headers.get('X-MKLink-Firmware-Family') || family) as ProbeFirmwareDownload['family'],
    }
  }

  async function connectDevice(req: ConnectRequest): Promise<DeviceStatus> {
    // Hardware readiness and target preparation have different completion
    // times. Poll only while the connect request is pending, without overlap.
    let pending = true
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      const status = await readStatus(true)
      if (pending && !status.probe_connected) timer = setTimeout(poll, 100)
    }
    timer = setTimeout(poll, 50)
    const stopWatching = () => {
      pending = false
      clearTimeout(timer)
    }
    try {
      return await selectAndConnect(req, stopWatching)
    } catch (error) {
      stopWatching()
      await refreshStatus()
      throw error
    } finally {
      stopWatching()
    }
  }

  async function selectAndConnect(req: ConnectRequest, stopWatching: () => void): Promise<DeviceStatus> {
    const { probe, ...settings } = req
    const connection = { ...settings, defer_symbols: true, ...(sharedRuntime.value ? { reuse_connected: true } : {}) }
    if (sharedRuntime.value) {
      const selection = await api<{ switched?: boolean; joined_owner?: boolean; owner_url?: string; desktop_view?: string; desktop_instance?: string; connection?: DeviceStatus }>('/api/runtime/select', {
        method: 'POST', body: JSON.stringify({ probe, port: req.port, connect: connection }),
      })
      if (selection.joined_owner) {
        if (selection.desktop_view && selection.desktop_instance) {
          const target = new URL(window.location.href)
          target.searchParams.set('mklink_view', selection.desktop_view)
          target.searchParams.set('mklink_adapter', selection.desktop_instance)
          navigateToRuntime(target.href)
        } else if (selection.owner_url) {
          navigateToRuntime(selection.owner_url)
        }
        return deviceStatus.value
      }
      if (selection.switched) {
        stopWatching()
        await refreshStatus()
        return selection.connection || deviceStatus.value
      }
    }
    const result = await api<DeviceStatus>('/api/device/connect', {
      method: 'POST',
      // Selection has resolved the identity to its current command port. Do
      // not send a stale COM number back after a USB re-enumeration.
      body: JSON.stringify(sharedRuntime.value && probe ? { ...connection, port: undefined } : connection),
    })
    stopWatching()
    await refreshStatus()
    return result
  }

  async function disconnectDevice(): Promise<void> {
    await api('/api/device/disconnect', { method: 'POST' })
    await refreshStatus()
  }

  async function setDebugSpeed(profile: string): Promise<{ clock_hz: number; profile_confirmed: boolean }> {
    return api('/api/device/debug-speed', { method: 'POST', body: JSON.stringify({ profile }) })
  }

  function refreshStatus(): Promise<DeviceStatus> {
    return readStatus(false)
  }

  async function readStatus(waitForProbe: boolean): Promise<DeviceStatus> {
    const request = ++statusRequest
    try {
      const s = await api<DeviceStatus>(waitForProbe ? '/api/device/status?wait_probe=true' : '/api/device/status')
      if (request === statusRequest) {
        recordStatusRestored()
        const previous = deviceStatus.value
        const source = s.axf
        const changed = source?.loaded && source.axf_path && (!previous.axf?.loaded
          || previous.axf.axf_path !== source.axf_path || previous.axf.display_name !== source.display_name)
        const rebuilt = source?.loaded && source.source_change && source.source_change.sequence !== previous.axf?.source_change?.sequence
        if (s.device_generation !== previous.device_generation || changed) resetDeviceSymbolCatalog()
        deviceStatus.value = s
        // Also follow an existing backend on startup and changes made by another
        // client on this backend. Never adopt a pending or failed parse.
        if ((changed || rebuilt) && source.axf_path) {
          try {
            publishActiveSymbols(source.axf_path, source.display_name)
            if (source.source_change) applyRebuiltRtt(source.source_change)
          } catch { /* A storage error must not mark a healthy probe disconnected. */ }
        }
      }
      return s
    } catch (error) {
      // The remote window is made inert by backend health; keep the last snapshot visible.
      if (IS_REMOTE || request !== statusRequest) return deviceStatus.value
      recordStatusFailure(error)
      deviceStatus.value = {
        connected: false,
        state: 'disconnected',
        mcu: null,
        idcode: null,
        port: null,
        axf: { loaded: false },
        device_generation: deviceStatus.value.device_generation,
      }
      return deviceStatus.value
    }
  }

  async function parseAxf(axf?: string, elfBackend?: 'builtin' | 'external', preserveCapture = false, displayName?: string) {
    const result = await api('/api/device/parse-axf', {
      method: 'POST',
      body: JSON.stringify({
        ...(axf ? { axf } : {}),
        ...(displayName && displayName !== axf ? { display_name: displayName.split(/[\\/]/).pop() } : {}),
        ...(elfBackend ? { elf_backend: elfBackend } : {}),
        ...(preserveCapture ? { preserve_capture: true } : {}),
      }),
    })
    const status = await refreshStatus()
    // A second client can finish a switch while this window refreshes its views.
    // Do not let the older parse receipt publish its path over a newer selection.
    const active = deviceStatus.value.axf?.loaded ? deviceStatus.value.axf : status.axf
    if (axf && active?.loaded && active.axf_path && !isSameFileSourcePath(active.axf_path, axf)) {
      throw new Error(tr('当前符号文件已切换', 'Active symbols changed') + ' · ' + active.axf_path)
    }
    return result
  }

  async function flashDevice(req: FlashRequest) {
    if (sharedRuntime.value) return exclusiveJob('flash', req)
    return api('/api/device/flash', {
      method: 'POST',
      body: JSON.stringify(req),
    })
  }

  async function resetDevice() {
    if (sharedRuntime.value) return exclusiveJob('reset')
    return api('/api/device/reset', { method: 'POST' })
  }

  async function setPowerOn(voltageMv: 1800 | 3300 | 5000, confirm5v = false) {
    return api('/api/device/power', {
      method: 'POST',
      body: JSON.stringify({
        voltage_mv: voltageMv,
        confirm_5v: confirm5v,
      }),
    })
  }

  async function rebootProbe() {
    const result = await api('/api/device/reboot', { method: 'POST' })
    await refreshStatus()
    return result
  }

  async function eraseDevice() {
    if (sharedRuntime.value) return exclusiveJob('erase')
    return api('/api/device/erase', { method: 'POST' })
  }

  async function haltDevice() {
    return api('/api/device/halt', { method: 'POST' })
  }

  async function resumeDevice() {
    return api('/api/device/resume', { method: 'POST' })
  }

  async function checkHardfault() {
    return api('/api/device/hardfault')
  }

  function startStatusPolling(intervalMs = 3000) {
    stopStatusPolling()
    refreshStatus()
    statusInterval = setInterval(refreshStatus, intervalMs)
  }

  function stopStatusPolling() {
    if (statusInterval) {
      clearInterval(statusInterval)
      statusInterval = null
    }
  }

  async function getProjectRoot(): Promise<{ project_root: string }> {
    return api('/api/project-root')
  }

  async function browseProjectRoot(path: string): Promise<{
    current: string
    parent: string
    dirs: { name: string; path: string }[]
    drives?: string[]
  }> {
    return api(`/api/project-root/browse?path=${encodeURIComponent(path)}`)
  }

  async function findRtt(sourcePath?: string): Promise<RttFindResponse> {
    return api('/api/rtt-find', {
      method: 'POST',
      body: JSON.stringify(sourcePath ? { source_path: sourcePath } : {}),
    })
  }

  async function writeRtt(data: Uint8Array, channel?: number): Promise<RttWriteResponse> {
    return api('/api/dash/rtt/write', {
      method: 'POST',
      body: JSON.stringify({ data_hex: toHexPayload(data), ...(channel === undefined ? {} : { channel }) }),
    })
  }

  async function setRttEncoding(encoding: RttEncoding): Promise<{ encoding: RttEncoding }> {
    return api('/api/dash/rtt/encoding', {
      method: 'POST',
      body: JSON.stringify({ encoding }),
    })
  }

  async function getProjectHistory(): Promise<ProjectHistory> {
    return api('/api/project-history')
  }

  async function addProjectHistory(path: string): Promise<ProjectHistory> {
    return api('/api/project-history', {
      method: 'POST',
      body: JSON.stringify({ path }),
    })
  }

  async function removeProjectHistory(path: string): Promise<ProjectHistory> {
    return api(`/api/project-history?path=${encodeURIComponent(path)}`, {
      method: 'DELETE',
    })
  }

  return {
    deviceStatus: readonly(deviceStatus),
    listPorts,
    listUartPorts,
    discoverPort,
    getProfiles,
    getConfig,
    updateConfig,
    uploadFileSource,
    trackUploadedSymbol,
    restoreSymbolTracking: () => restoreSymbolSource(symbolTrackingActions),
    getConfigStatus,
    getProjectInfo,
    getRttConfig,
    updateRttConfig,
    getMicrokeenInfo,
    probeFirmwareCheck,
    upgradeProbeFirmware,
    downloadProbeFirmware,
    bindProbe,
    connectDevice,
    disconnectDevice,
    openExistingProbe: (probe: string) => api<{browser_requested: boolean}>('/api/desktop/open-existing', {
      method: 'POST', body: JSON.stringify({ probe }),
    }),
    setDebugSpeed,
    refreshStatus,
    flashDevice,
    resetDevice,
    setPowerOn,
    rebootProbe,
    eraseDevice,
    haltDevice,
    resumeDevice,
    checkHardfault,
    parseAxf,
    startStatusPolling,
    stopStatusPolling,
    getProjectRoot,
    browseProjectRoot,
    findRtt,
    writeRtt,
    setRttEncoding,
    getProjectHistory,
    addProjectHistory,
    removeProjectHistory,
  }
}
