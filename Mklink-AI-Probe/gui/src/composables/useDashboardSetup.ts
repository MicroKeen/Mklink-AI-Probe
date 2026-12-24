import { displayError } from '../lib/requestError'
import type { SemanticExecutionContext } from '../lib/frontendControl'
import { computed, readonly, ref } from 'vue'
import { switchWatchProfile } from './useWatchProfile'
import { useMklinkApi } from './useMklinkApi'
import { useSymbolCatalog } from './useSymbolCatalog'
import { useToast } from './useToast'
import { tr } from './useLanguage'
import {
  DESKTOP_SETTINGS_CHANGED_EVENT,
  isSameFileSourcePath,
  isSymbolFilePath,
  loadDesktopSettings,
} from '../lib/desktopSettings'
import { publishActiveSymbols } from '../lib/activeSymbolSource'
import { rememberSymbolPath } from '../lib/symbolPathHistory'
import { pickSymbolFile } from '../lib/filePicker'
import { onConnectionSymbolsReady, refreshRttAddressForSymbol } from '../lib/rttSymbolAddress'
import type { AxlStatus } from '../types/mklink'

const connecting = ref(false)
const disconnecting = ref(false)
const loadingSymbols = ref(false)
const connectionError = ref('')
const symbolPath = ref('')
const symbolDisplayPath = ref('')
let settingsListenerReady = false

function syncSettings(): void {
  if (typeof window === 'undefined') return
  const settings = loadDesktopSettings(window.localStorage)
  symbolPath.value = settings.symbolPath
  symbolDisplayPath.value = settings.symbolDisplayPath || settings.symbolPath
}

function ensureSettingsListener(): void {
  if (settingsListenerReady || typeof window === 'undefined') return
  settingsListenerReady = true
  syncSettings()
  window.addEventListener(DESKTOP_SETTINGS_CHANGED_EVENT, syncSettings)
}

export function useDashboardSetup() {
  ensureSettingsListener()
  const api = useMklinkApi()
  const catalog = useSymbolCatalog()
  const toast = useToast()
  const loadedSymbolName = computed(() => {
    const active = api.deviceStatus.value.axf
    if (!active?.loaded || !active.axf_path) return ''
    const path = active.display_name || (isSameFileSourcePath(active.axf_path, symbolPath.value)
      ? symbolDisplayPath.value : active.axf_path)
    return path.split(/[\\/]/).pop() || ''
  })

  async function refreshRttForSymbols(path: string): Promise<void> {
    const refreshed = await refreshRttAddressForSymbol(
      window.localStorage,
      path,
      api.findRtt,
    )
    if (refreshed.error) {
      toast.warn(
        tr('AXF 已加载，但 RTT 地址自动刷新失败：', 'AXF loaded, but automatic RTT address refresh failed: ')
        + (refreshed.error instanceof Error ? refreshed.error.message : String(refreshed.error)),
      )
    }
  }

  async function quickConnect(context?: SemanticExecutionContext): Promise<boolean> {
    if (api.deviceStatus.value.connected || connecting.value) return true
    connecting.value = true
    connectionError.value = ''
    try {
      const path = symbolPath.value.trim()
      await (context ? useMklinkApi(context) : api).connectDevice({
        restore_last: true,
        ...(isSymbolFilePath(path) ? { axf: path } : {}),
      })
      await onConnectionSymbolsReady(api.deviceStatus, path, refreshRttForSymbols)
      toast.success(tr('设备已连接', 'Device connected'))
      return true
    } catch (cause) {
      connectionError.value = tr('连接失败：', 'Connection failed: ') + displayError(cause)
      return false
    } finally {
      connecting.value = false
    }
  }

  async function quickDisconnect(): Promise<boolean> {
    if (!api.deviceStatus.value.connected || disconnecting.value) return true
    disconnecting.value = true
    connectionError.value = ''
    try {
      await api.disconnectDevice()
      toast.info(tr('设备已断开，所有采集已停止', 'Device disconnected. All captures stopped.'))
      return true
    } catch (cause) {
      connectionError.value = tr('断开失败：', 'Disconnect failed: ') + displayError(cause)
      return false
    } finally {
      disconnecting.value = false
    }
  }

  function clearConnectionError(): void {
    connectionError.value = ''
  }

  async function parseSymbolPath(path: string, context?: SemanticExecutionContext, onLoaded?: () => void, displayName?: string, current = () => true): Promise<boolean> {
    if (!isSymbolFilePath(path)) return false
    loadingSymbols.value = true
    try {
      // Avoid applying viewer settings from the previous image while RTT discovery
      // is still holding the shared backend's operation slot.
      const result = await switchWatchProfile(async () => {
        const result = await (context ? useMklinkApi(context) : api).parseAxf(path, undefined, true, displayName) as AxlStatus
        if (!current()) return null
        if (!result.loaded) throw new Error(displayError(result.error) || tr('AXF / ELF 解析失败', 'AXF / ELF parsing failed'))
        if (!isSameFileSourcePath(path, result.axf_path)) {
          throw new Error(tr('后端未切换到所选符号文件', 'The backend did not switch to the selected symbol file') + ' · ' + (result.axf_path || '—'))
        }
        publishActiveSymbols(path, displayName)
        rememberSymbolPath(window.localStorage, path, displayName)
        syncSettings()
        onLoaded?.()
        if (api.deviceStatus.value.connected) await refreshRttForSymbols(path)
        return result
      })
      if (!result || !current()) return false
      try {
        // Reuse a catalog fetch started by a mounted view. A same-path reparse
        // is detected by the catalog's generation/fingerprint check.
        await catalog.ensureLoaded()
      } catch (error) {
        toast.error(tr('符号目录刷新失败: ', 'Failed to refresh symbol catalog: ') + displayError(error))
        return false
      }
      if (!current()) return false
      toast.success(tr(`已加载 ${result.variable_count || 0} 个可读变量`, `Loaded ${result.variable_count || 0} readable variables`))
      return true
    } catch (cause) {
      if (current()) toast.error(tr('符号加载失败：', 'Failed to load symbols: ') + (cause instanceof Error ? cause.message : String(cause)))
      return false
    } finally {
      loadingSymbols.value = false
    }
  }

  function parseSelectedSymbols(context?: SemanticExecutionContext): Promise<boolean> {
    return activateSymbolPath(symbolPath.value, symbolDisplayPath.value, context)
  }

  function activateSymbolPath(path: string, displayName?: string, context?: SemanticExecutionContext, current?: () => boolean): Promise<boolean> {
    if (loadingSymbols.value) return Promise.resolve(false)
    return parseSymbolPath(path.trim(), context, undefined, displayName, current)
  }

  async function loadSymbolFile(): Promise<boolean> {
    if (loadingSymbols.value) return false
    loadingSymbols.value = true
    try {
      const selected = await pickSymbolFile()
      if (!selected) return false
      let path: string
      let displayPath: string
      let track: (() => void) | undefined
      if (typeof selected === 'string') {
        path = displayPath = selected
      } else {
        const uploaded = await api.uploadFileSource('symbol', selected, false)
        path = uploaded.path
        displayPath = uploaded.source_kind === 'local' ? path : uploaded.name || selected.name
        track = () => api.trackUploadedSymbol(selected, uploaded)
      }
      return await parseSymbolPath(path, undefined, track, displayPath)
    } catch (cause) {
      toast.error(tr('选择 AXF / ELF 失败：', 'Failed to select AXF / ELF: ') + (cause instanceof Error ? cause.message : String(cause)))
      return false
    } finally {
      loadingSymbols.value = false
    }
  }

  return {
    connecting: readonly(connecting),
    disconnecting: readonly(disconnecting),
    loadingSymbols: readonly(loadingSymbols),
    connectionError: readonly(connectionError),
    symbolPath: readonly(symbolPath),
    loadedSymbolName,
    symbolDisplayPath: readonly(symbolDisplayPath),
    hasSymbolSource: computed(() => isSymbolFilePath(symbolPath.value)),
    quickConnect,
    quickDisconnect,
    clearConnectionError,
    loadSymbolFile,
    activateSymbolPath,
    parseSelectedSymbols,
  }
}
