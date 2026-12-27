import type { SemanticExecutionContext } from './frontendControl'
import { ref } from 'vue'
import { fileContentStamp } from './fileContent'
import { readSymbolHandle, saveSymbolHandle, type SavedSymbolHandle } from './symbolHandleStore'
import { symbolFileHandle } from './filePicker'
import { isSameFileSourcePath, loadDesktopSettings, saveDesktopSettings } from './desktopSettings'
import type { UploadedFileSource } from '../types/mklink'

export const trackedSymbolPath = ref('')
export const trackedSymbolError = ref('')
export const trackedSymbolPending = ref(0)
let revision = 0
let selection = 0
let cancel: (() => void) | undefined
type ReloadResult = { state?: string; rtt_addr?: string; address_changed?: boolean }
type ReloadScope = 'symbols' | 'rtt' | 'auto'
let reload: ((context?: SemanticExecutionContext, scope?: ReloadScope) => Promise<ReloadResult>) | undefined

interface SymbolTrackingActions {
  automatic?(path: string, sha256: string): Promise<'ready' | 'synced' | 'wait'>
  upload(file: File, context?: SemanticExecutionContext): Promise<UploadedFileSource>
  reload(path: string, expectedPath: string, context?: SemanticExecutionContext, scope?: ReloadScope): Promise<ReloadResult>
}

export async function reloadTrackedSymbolSource(context?: SemanticExecutionContext, scope?: ReloadScope): Promise<ReloadResult | false> {
  if (!trackedSymbolPending.value || !reload) return false
  return reload(context, scope)
}

export async function restoreSymbolSource(actions: SymbolTrackingActions): Promise<void> {
  const before = selection
  const saved = await readSymbolHandle().catch(() => undefined)
  if (before !== selection || !saved || !isSameFileSourcePath(loadDesktopSettings(window.localStorage).symbolPath, saved.source.path)) return
  startTracking(saved, actions)
}

export function trackSymbolSource(file: File, source: UploadedFileSource, actions: SymbolTrackingActions): void {
  ++selection
  cancel?.()
  trackedSymbolPath.value = ''
  trackedSymbolError.value = ''
  trackedSymbolPending.value = 0
  reload = undefined
  const handle = symbolFileHandle(file)
  const record = handle ? { handle, source, lastModified: file.lastModified } : null
  void saveSymbolHandle(record)
  if (record) startTracking(record, actions)
}

function startTracking({ handle, source, lastModified }: SavedSymbolHandle, actions: SymbolTrackingActions): void {
  cancel?.()
  let stopped = false
  let busy = false
  let timer: ReturnType<typeof setTimeout> | undefined
  let path = source.path
  let stamp = `${source.sha256}:${lastModified}`
  let observed = stamp
  let readError = ''
  let pending: { stamp: string, attempted?: boolean } | undefined
  const current = () => !stopped && isSameFileSourcePath(loadDesktopSettings(window.localStorage).symbolPath, path)
  const clear = () => {
    trackedSymbolPath.value = ''
    trackedSymbolPending.value = 0
    reload = undefined
  }
  cancel = () => { stopped = true; if (timer !== undefined) clearTimeout(timer) }
  trackedSymbolPath.value = path
  reload = async (context, scope = 'symbols') => {
    if (busy) throw new Error('Symbol reload is already in progress')
    if (!current() || !pending) { clear(); throw new Error('The selected symbol source changed') }
    busy = true
    const selected = pending
    try {
      const latest = await handle.getFile()
      const freshStamp = `${await fileContentStamp(latest)}:${latest.lastModified}`
      if (freshStamp !== selected.stamp) throw new Error('文件已再次更新，请等待编译完成后重新解析 / File changed again; retry when the build is complete.')
      const uploaded = await actions.upload(latest, context)
      if (!current()) throw new Error('The selected symbol source changed')
      const result = await actions.reload(uploaded.path, path, context, scope)
      if (result.state !== 'applied') throw new Error('Symbols were not reloaded')
      const settings = loadDesktopSettings(window.localStorage)
      if (stopped || (!current() && !isSameFileSourcePath(settings.symbolPath, uploaded.path))) throw new Error('The selected symbol source changed')
      if (scope === 'rtt') return result
      path = uploaded.path
      saveDesktopSettings(window.localStorage, { ...settings, symbolPath: path,
        symbolDisplayPath: uploaded.name || latest.name, rttAddress: result.rtt_addr || '' })
      trackedSymbolPath.value = path
      void saveSymbolHandle({ handle, source: uploaded, lastModified: latest.lastModified })
      stamp = selected.stamp
      if (pending === selected) { pending = undefined; trackedSymbolPending.value = 0 }
      trackedSymbolError.value = ''
      return result
    } catch (error) {
      if (current()) trackedSymbolError.value = error instanceof Error ? error.message : String(error)
      throw error
    } finally { busy = false }
  }
  const poll = async () => {
    if (!current()) { if (!stopped) clear(); return }
    let delay = 1000
    try {
      const next = await handle.getFile()
      const hash = await fileContentStamp(next)
      const nextStamp = `${hash}:${next.lastModified}`
      if (!current()) return
      if (readError && trackedSymbolError.value === readError) trackedSymbolError.value = ''
      readError = ''
      if (nextStamp === stamp && pending) { pending = undefined; trackedSymbolPending.value = 0 }
      if (nextStamp !== observed) {
        observed = nextStamp
        if (nextStamp !== stamp) delay = 250
      } else if (nextStamp !== stamp && nextStamp !== pending?.stamp) {
        pending = { stamp: nextStamp }
        trackedSymbolPending.value = ++revision
      }
      const selected = pending
      if (selected?.stamp === nextStamp && !busy && !selected.attempted && actions.automatic) {
        const ready = await actions.automatic(path, hash)
        if (busy || !current() || selected !== pending) return
        if (ready === 'synced') {
          stamp = nextStamp
          pending = undefined
          trackedSymbolPending.value = 0
          trackedSymbolError.value = ''
        } else if (ready === 'ready' && reload) {
          selected.attempted = true
          await reload(undefined, 'auto')
        }
      }
    } catch (error) {
      readError = error instanceof DOMException && error.name === 'NotAllowedError'
        ? '请重新选择原 ELF / AXF 以恢复读取权限。 / Select the original file again to restore read access.'
        : error instanceof Error ? error.message : String(error)
      if (current()) trackedSymbolError.value = readError
    } finally {
      if (current()) timer = setTimeout(poll, delay)
    }
  }
  timer = setTimeout(poll, 1000)
}
