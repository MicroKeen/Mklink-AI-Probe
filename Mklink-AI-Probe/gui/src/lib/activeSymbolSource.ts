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
    rttRevision: same ? current.rttRevision : undefined,
  })
}

// Shared by ordinary device polling and RTT polling. A later manual correction
// must survive navigation back to the RTT tab and repeated status responses.
export function applyRebuiltRtt(change: { sequence: number, axf_path: string, rtt_addr?: string | null }) {
  const storage = window.localStorage
  const current = loadDesktopSettings(storage)
  if (!isSameFileSourcePath(current.symbolPath, change.axf_path)) return
  const revision = String(change.sequence)
  if (current.rttRevision === revision || Number(current.rttRevision) > change.sequence) return
  saveDesktopSettings(storage, { ...current, rttAddress: change.rtt_addr || '', rttRevision: revision })
}
