import { isTauri } from '@tauri-apps/api/core'

export function timestampedLogName(prefix: string, now = new Date()): string {
  return `${prefix}-${now.toISOString().replace(/[:.]/g, '-')}.log`
}

export function downloadTextFile(filename: string, text: string): void {
  if (isTauri()) {
    void saveTextFile(filename, text)
    return
  }
  downloadBlobFile(filename, new Blob([text], { type: 'text/plain;charset=utf-8' }))
}

export function downloadBlobFile(filename: string, blob: Blob): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  try {
    link.click()
  } finally {
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
}

export async function saveBlobFile(filename: string, blob: Blob, startIn?: 'desktop'): Promise<boolean> {
  return (await saveBlobFileName(filename, blob, startIn)) !== null
}

export async function saveBlobFileName(filename: string, blob: Blob, startIn?: 'desktop'): Promise<string | null> {
  if (!isTauri()) {
    const picker = (window as Window & {
      showSaveFilePicker?: (options?: unknown) => Promise<{
        name: string
        createWritable: () => Promise<{
          write: (value: Blob) => Promise<void>
          close: () => Promise<void>
        }>
      }>
    }).showSaveFilePicker
    // Downloads/exports may finish after the click's transient activation has
    // expired (or originate from gui_control). The browser's normal download
    // path does not require opening a privileged file picker at that point.
    if (picker && navigator.userActivation?.isActive !== false) {
      let handle: Awaited<ReturnType<NonNullable<typeof picker>>>
      try {
        const extension = filename.match(/\.([A-Za-z0-9]+)$/)?.[1]?.toLowerCase() || 'bin'
        handle = await picker.call(window, {
          suggestedName: filename,
          ...(startIn ? { startIn } : {}),
          types: [{
            description: 'MKLink Data',
            accept: { 'application/octet-stream': [`.${extension}`] },
          }],
        })
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return null
        // Only picker permission/activation denial can fall back. A write
        // failure after selecting a file must be reported, never saved twice.
        if (!(error instanceof DOMException && error.name === 'SecurityError')) throw error
        downloadBlobFile(filename, blob)
        return filename
      }
      const writable = await handle.createWritable()
      await writable.write(blob)
      await writable.close()
      return handle.name || filename
    }
    downloadBlobFile(filename, blob)
    return filename
  }
  const { save } = await import('@tauri-apps/plugin-dialog')
  const extension = filename.match(/\.([A-Za-z0-9]+)$/)?.[1]?.toLowerCase() || 'txt'
  let defaultPath = filename
  if (startIn === 'desktop') {
    const { desktopDir, join } = await import('@tauri-apps/api/path')
    defaultPath = await join(await desktopDir(), filename)
  }
  const path = await save({
    defaultPath,
    filters: [{ name: 'MKLink Data', extensions: [extension] }],
  })
  if (!path) return null
  const { invoke } = await import('@tauri-apps/api/core')
  const bytes = new Uint8Array(await blob.arrayBuffer())
  if (bytes.byteLength > 1024 * 1024) {
    const encodedPath = btoa(String.fromCharCode(...new TextEncoder().encode(path)))
    await invoke('write_file_raw', bytes, { headers: { 'x-mklink-path': encodedPath } })
  } else {
    await invoke('write_file', { path, contents: Array.from(bytes) })
  }
  return path.split(/[\\/]/).pop() || filename
}

export function saveTextFile(filename: string, text: string): Promise<boolean> {
  return saveBlobFile(filename, new Blob([text], { type: 'text/plain;charset=utf-8' }))
}

/** Native images use a save dialog; Web images use the browser download location. */
export function saveImageFile(filename: string, blob: Blob): Promise<boolean> {
  if (isTauri()) return saveBlobFile(filename, blob)
  downloadBlobFile(filename, blob)
  return Promise.resolve(true)
}
