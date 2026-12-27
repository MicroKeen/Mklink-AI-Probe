import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.doUnmock('@tauri-apps/plugin-dialog')
  vi.doUnmock('@tauri-apps/api/core')
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.resetModules()
})

async function loadPickerWithDialog(result: unknown) {
  vi.doMock('@tauri-apps/api/core', () => ({ isTauri: () => true }))
  const open = vi.fn().mockResolvedValue(result)
  vi.doMock('@tauri-apps/plugin-dialog', () => ({ open }))
  return { open, picker: await import('./filePicker') }
}

describe('file picker', () => {
  it('selects one native directory and remembers its starting location', async () => {
    const { open, picker } = await loadPickerWithDialog('F:/日志')
    expect(await picker.pickDirectory('保存日志', 'F:/logs')).toBe('F:/日志')
    expect(open).toHaveBeenCalledWith({ directory: true, multiple: false, title: '保存日志', defaultPath: 'F:/logs' })
  })
  it('cancels directory selection without a default and propagates dialog failures', async () => {
    const { open, picker } = await loadPickerWithDialog(null)
    expect(await picker.pickDirectory('保存日志')).toBeNull()
    expect(open).toHaveBeenCalledWith({ directory: true, multiple: false, title: '保存日志' })
    open.mockRejectedValueOnce(new Error('unavailable'))
    await expect(picker.pickDirectory('保存日志')).rejects.toThrow('unavailable')
  })
  it('opens a single SVD file in the desktop dialog', async () => {
    const { open, picker } = await loadPickerWithDialog('F:/chip.svd')
    expect(await picker.pickSvdFile()).toBe('F:/chip.svd')
    expect(open).toHaveBeenCalledWith({ multiple: false, filters: [{ name: 'CMSIS SVD / HPM XML', extensions: ['svd', 'xml'] }] })
  })
  it('accepts vendor XML in the browser file picker', async () => {
    vi.doMock('@tauri-apps/api/core', () => ({ isTauri: () => false }))
    const selected = new File(['<device/>'], 'HPM5301_svd.xml')
    vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(function () {
      expect(this.accept).toBe('.svd,.xml')
      Object.defineProperty(this, 'files', { configurable: true, value: [selected] })
      this.dispatchEvent(new Event('change'))
    })
    const picker = await import('./filePicker')
    await expect(picker.pickSvdFile()).resolves.toBe(selected)
  })
  it('retains a symbol handle and calls the browser picker with its Window receiver', async () => {
    vi.doMock('@tauri-apps/api/core', () => ({ isTauri: () => false }))
    const selected = new File(['ELF'], 'app.axf')
    const handle = { kind: 'file' as const, name: selected.name, getFile: vi.fn().mockResolvedValue(selected) }
    vi.stubGlobal('showOpenFilePicker', vi.fn(function (this: Window) {
      expect(this).toBe(window)
      return Promise.resolve([handle])
    }))
    const picker = await import('./filePicker')
    expect(await picker.pickSymbolFile()).toBe(selected)
    expect(picker.symbolFileHandle(selected)).toBe(handle)
    expect(await picker.pickTrackedFirmwareFiles()).toEqual([{ kind: 'tracked-browser-firmware', file: selected, handle }])
  })
  it('opens an AXF/ELF single-file dialog', async () => {
    const { open, picker } = await loadPickerWithDialog('C:\\firmware\\app.axf')

    await expect(picker.pickSymbolFile()).resolves.toBe('C:\\firmware\\app.axf')
    expect(open).toHaveBeenCalledWith({
      multiple: false,
      filters: [{ name: 'AXF / ELF', extensions: ['axf', 'elf', 'out'] }],
    })
  })

  it('returns null when the dialog is cancelled', async () => {
    const { picker } = await loadPickerWithDialog(null)

    await expect(picker.pickSymbolFile()).resolves.toBeNull()
  })

  it('returns null when the Tauri dialog plugin is unavailable', async () => {
    vi.doMock('@tauri-apps/api/core', () => ({ isTauri: () => true }))
    vi.doMock('@tauri-apps/plugin-dialog', () => {
      throw new Error('dialog plugin unavailable')
    })
    const picker = await import('./filePicker')

    await expect(picker.pickSymbolFile()).resolves.toBeNull()
  })

  it('opens a native browser file input when Tauri is unavailable', async () => {
    vi.doMock('@tauri-apps/api/core', () => ({ isTauri: () => false }))
    const selected = new File(['ELF'], 'firmware.axf', { type: 'application/octet-stream' })
    const click = vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(function () {
      expect(this.accept).toBe('.axf,.elf,.out')
      Object.defineProperty(this, 'files', { configurable: true, value: [selected] })
      this.dispatchEvent(new Event('change'))
    })
    const picker = await import('./filePicker')

    await expect(picker.pickSymbolFile()).resolves.toBe(selected)
    expect(click).toHaveBeenCalledOnce()
  })

  it('returns a tracked browser firmware handle when the File System Access API is available', async () => {
    vi.doMock('@tauri-apps/api/core', () => ({ isTauri: () => false }))
    const selected = new File(['firmware'], 'demo.bin', { lastModified: 123 })
    const handle = {
      kind: 'file' as const,
      name: selected.name,
      getFile: vi.fn().mockResolvedValue(selected),
    }
    const showOpenFilePicker = vi.fn().mockResolvedValue([handle])
    vi.stubGlobal('showOpenFilePicker', showOpenFilePicker)
    const picker = await import('./filePicker')

    await expect(picker.pickTrackedFirmwareFiles()).resolves.toEqual([{
      kind: 'tracked-browser-firmware',
      file: selected,
      handle,
    }])
    expect(picker.supportsTrackedFirmwarePicker()).toBe(true)
    expect(showOpenFilePicker).toHaveBeenCalledWith({
      multiple: false,
      excludeAcceptAllOption: true,
      types: [{
        description: 'BIN / HEX / ELF / AXF',
        accept: { 'application/octet-stream': ['.bin', '.hex', '.elf', '.axf'] },
      }],
    })
  })
})
