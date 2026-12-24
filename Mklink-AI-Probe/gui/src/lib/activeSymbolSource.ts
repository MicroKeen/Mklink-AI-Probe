import { isSameFileSourcePath, isSymbolFilePath, loadDesktopSettings, saveDesktopSettings } from './desktopSettings'

// Only publish a path the backend actually activated. Browser names are labels,
// never paths for reconnecting, searching RTT or attaching a client.
export function publishActiveSymbols(path: string, displayName?: string) {
  if (!isSymbolFilePath(path)) return
  const storage = window.localStorage
  const current = loadDesktopSettings(storage)
  const same = isSameFileSourcePath(current.symbolPath, path)
  const label = displayName || (same ? current.symbolDisplayPath : '') || ''
  const symbolDisplayPath = isSameFileSourcePath(label, path) ? '' : label
  if (same && (current.symbolDisplayPath || '') === symbolDisplayPath) return
  saveDesktopSettings(storage, {
    ...current,
    symbolPath: path,
    symbolDisplayPath,
    rttAddress: same ? current.rttAddress : '',
  })
}
