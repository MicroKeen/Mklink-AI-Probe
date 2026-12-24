import { isTauri } from '@tauri-apps/api/core'
import { IS_REMOTE } from './runtimeEndpoint'
import { takeGuiFile, takeGuiDirectory } from './guiFileSelection'

const SYMBOL_FILTER = { name: 'AXF / ELF', extensions: ['axf', 'elf', 'out'] }
const FIRMWARE_FILTER = { name: 'BIN / HEX / ELF / AXF', extensions: ['bin', 'hex', 'elf', 'axf'] }
const FLM_FILTER = { name: 'CMSIS Flash Algorithm', extensions: ['flm'] }

export type PickedFile = string | File | null

export async function pickDirectory(title: string, defaultPath?: string): Promise<string | null> {
  const selected = takeGuiDirectory()
  if (selected) return selected
  const { open } = await import('@tauri-apps/plugin-dialog')
  const result = await open({ directory: true, multiple: false, title, ...(defaultPath ? { defaultPath } : {}) })
  return typeof result === 'string' ? result : null
}
const symbolHandles = new WeakMap<File, BrowserFirmwareFileHandle>()

export function symbolFileHandle(file: File): BrowserFirmwareFileHandle | undefined {
  return symbolHandles.get(file)
}

export interface BrowserFirmwareFileHandle {
  readonly kind: 'file'
  readonly name: string
  getFile(): Promise<File>
}

export interface TrackedBrowserFirmwareFile {
  readonly kind: 'tracked-browser-firmware'
  readonly file: File
  readonly handle: BrowserFirmwareFileHandle
}

export type PickedFirmwareSource = string | File | TrackedBrowserFirmwareFile

interface FirmwarePickerWindow extends Window {
  showOpenFilePicker?: (options: {
    multiple: boolean
    excludeAcceptAllOption: boolean
    types: Array<{
      description: string
      accept: Record<string, string[]>
    }>
  }) => Promise<BrowserFirmwareFileHandle[]>
}

function pickBrowserFiles(filter: { name: string, extensions: string[] }, multiple: boolean): Promise<File[]> {
  return new Promise(resolve => {
    const input = document.createElement('input')
    input.type = 'file'
    input.multiple = multiple
    input.accept = filter.extensions.map(extension => `.${extension}`).join(',')
    const finish = (files: File[]) => {
      input.remove()
      resolve(files)
    }
    input.addEventListener('change', () => finish(Array.from(input.files || [])), { once: true })
    input.addEventListener('cancel', () => finish([]), { once: true })
    input.click()
  })
}

async function pickBrowserFile(filter: { name: string, extensions: string[] }): Promise<File | null> {
  return (await pickBrowserFiles(filter, false))[0] ?? null
}

export function repickFirmwareCopy(): Promise<File | null> {
  return pickBrowserFile(FIRMWARE_FILTER)
}

async function pickFile(filter: { name: string, extensions: string[] }): Promise<PickedFile> {
  const selected = takeGuiFile()
  if (selected) return selected
  if (!isTauri()) return pickBrowserFile(filter)
  try {
    const { open } = await import('@tauri-apps/plugin-dialog')
    const result = await open({ multiple: false, filters: [filter] })
    return typeof result === 'string' ? result : null
  } catch {
    return null
  }
}

export async function pickSymbolFile(): Promise<PickedFile> {
  const selected = takeGuiFile()
  if (selected) return selected
  const picker = (window as FirmwarePickerWindow).showOpenFilePicker
  if (isTauri() || typeof picker !== 'function') return pickFile(SYMBOL_FILTER)
  try {
    const [handle] = await picker.call(window, {
      multiple: false, excludeAcceptAllOption: true,
      types: [{ description: SYMBOL_FILTER.name, accept: { 'application/octet-stream': ['.axf', '.elf', '.out'] } }],
    })
    if (!handle) return null
    const file = await handle.getFile()
    symbolHandles.set(file, handle)
    return file
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null
    return pickBrowserFile(SYMBOL_FILTER)
  }
}

export function pickFlmFiles(): Promise<Array<string | File>> {
  return pickFiles(FLM_FILTER, true)
}

export function pickSvdFile(): Promise<PickedFile> {
  return pickFile({ name: 'CMSIS SVD / HPM XML', extensions: ['svd', 'xml'] })
}

export function pickFirmwareFiles(multiple = false): Promise<Array<string | File>> {
  return pickFiles(FIRMWARE_FILTER, multiple)
}

async function pickFiles(filter: typeof FLM_FILTER, multiple: boolean): Promise<Array<string | File>> {
  const selected = takeGuiFile()
  if (selected) return [selected]
  if (IS_REMOTE || !isTauri()) return pickBrowserFiles(filter, multiple)
  try {
    const { open } = await import('@tauri-apps/plugin-dialog')
    const result: unknown = await open({ multiple, filters: [filter] })
    if (typeof result === 'string') return [result]
    return Array.isArray(result) ? result.filter((item: unknown): item is string => typeof item === 'string') : []
  } catch {
    return []
  }
}

export function supportsTrackedFirmwarePicker(): boolean {
  return !isTauri() && typeof (window as FirmwarePickerWindow).showOpenFilePicker === 'function'
}

export async function pickTrackedFirmwareFiles(multiple = false): Promise<PickedFirmwareSource[]> {
  const selected = takeGuiFile()
  if (selected) return [selected]
  if (isTauri()) return pickFirmwareFiles(multiple)

  const picker = (window as FirmwarePickerWindow).showOpenFilePicker
  if (typeof picker !== 'function') {
    const selected = await pickBrowserFile(FIRMWARE_FILTER)
    return selected ? [selected] : []
  }

  try {
    const handles = await picker.call(window, {
      multiple,
      excludeAcceptAllOption: true,
      types: [{
        description: FIRMWARE_FILTER.name,
        accept: { 'application/octet-stream': ['.bin', '.hex', '.elf', '.axf'] },
      }],
    })
    return Promise.all(handles.map(async handle => ({
      kind: 'tracked-browser-firmware' as const,
      file: await handle.getFile(),
      handle,
    })))
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return []
    const selected = await pickBrowserFile(FIRMWARE_FILTER)
    return selected ? [selected] : []
  }
}

export function isTrackedBrowserFirmwareFile(
  source: PickedFirmwareSource,
): source is TrackedBrowserFirmwareFile {
  return typeof source === 'object'
    && source !== null
    && !(source instanceof File)
    && source.kind === 'tracked-browser-firmware'
}

export async function listenForFirmwarePathDrops(
  onDrop: (paths: string[]) => void,
  onHover?: (active: boolean) => void,
): Promise<() => void> {
  if (IS_REMOTE || !isTauri()) return () => undefined
  const { getCurrentWebview } = await import('@tauri-apps/api/webview')
  return getCurrentWebview().onDragDropEvent(event => {
    if (event.payload.type === 'drop') {
      onHover?.(false)
      onDrop(event.payload.paths)
    } else if (event.payload.type === 'over') {
      onHover?.(true)
    } else {
      onHover?.(false)
    }
  })
}
