import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fileContentStamp } from './fileContent'
vi.mock('./fileContent', () => ({ fileContentStamp: (file: File) => file.text() }))
import { loadDesktopSettings, saveDesktopSettings } from './desktopSettings'
const handles = vi.hoisted(() => new WeakMap<File, { getFile(): Promise<File> }>())
vi.mock('./filePicker', () => ({ symbolFileHandle: (file: File) => handles.get(file) }))
import { trackSymbolSource, trackedSymbolError, trackedSymbolPending, reloadTrackedSymbolSource } from './trackedSymbolSource'

beforeEach(() => { vi.useFakeTimers(); const values = new Map<string, string>(); vi.stubGlobal('localStorage', { getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => values.set(k, v) }) })
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals() })

describe('browser symbol tracking', () => {
  async function setup(sourceKind?: 'local', automatic?: () => Promise<'ready' | 'synced' | 'wait'>) {
    const original = new File(['old'], 'app.axf', { lastModified: 1 })
    const rebuilt = new File(['new'], 'app.axf', { lastModified: 1 })
    const getFile = vi.fn().mockResolvedValue(rebuilt)
    handles.set(original, { getFile })
    const source = { source_kind: sourceKind, path: '/cache/old.axf', name: 'app.axf', size: 3, sha256: await fileContentStamp(original) }
    const upload = vi.fn().mockResolvedValue({ ...source, path: '/cache/new.axf', sha256: await fileContentStamp(rebuilt) })
    const actions = { upload, automatic, reload: vi.fn().mockResolvedValue({ state: 'applied', rtt_addr: '0x20000040' }) }
    saveDesktopSettings(window.localStorage, { ...loadDesktopSettings(window.localStorage), symbolPath: source.path, rttAddress: '0x20000020' })
    trackSymbolSource(original, source, actions)
    return { actions, getFile }
  }

  it('waits for idle, uploads the latest stable build once and updates RTT', async () => {
    const automatic = vi.fn(async (): Promise<'ready' | 'wait'> => 'wait')
    const { actions, getFile } = await setup(undefined, automatic)
    await vi.advanceTimersByTimeAsync(1500)
    expect(actions.upload).not.toHaveBeenCalled()
    getFile.mockResolvedValue(new File(['third'], 'app.axf', { lastModified: 3 }))
    automatic.mockResolvedValue('ready')
    await vi.advanceTimersByTimeAsync(4200)
    expect(actions.upload).toHaveBeenCalledOnce()
    expect(await actions.upload.mock.calls[0]![0].text()).toBe('third')
    expect(actions.reload).toHaveBeenCalledWith('/cache/new.axf', '/cache/old.axf', undefined, 'auto')
    expect(trackedSymbolPending.value).toBe(0)
    expect(loadDesktopSettings(window.localStorage)).toMatchObject({ symbolPath: '/cache/new.axf', rttAddress: '0x20000040' })
  })

  it('does not upload a rebuilt file the shared backend has already parsed', async () => {
    const { actions } = await setup('local', async () => 'synced')
    await vi.advanceTimersByTimeAsync(3100)
    expect(actions.upload).not.toHaveBeenCalled()
    expect(trackedSymbolPending.value).toBe(0)
  })

  it('only prompts for stable changed bytes, and switches symbols and RTT only after explicit reload', async () => {
    const { actions } = await setup()
    await vi.advanceTimersByTimeAsync(1100)
    expect(trackedSymbolPending.value).toBe(0)
    await vi.advanceTimersByTimeAsync(150)
    expect(trackedSymbolPending.value).toBeGreaterThan(0)
    expect(actions.upload).not.toHaveBeenCalled()
    expect(actions.reload).not.toHaveBeenCalled()
    expect(loadDesktopSettings(window.localStorage)).toMatchObject({ symbolPath: '/cache/old.axf', rttAddress: '0x20000020' })
    expect(await reloadTrackedSymbolSource()).toMatchObject({ state: 'applied' })
    expect(actions.upload).toHaveBeenCalledOnce()
    expect(actions.reload).toHaveBeenCalledWith('/cache/new.axf', '/cache/old.axf', undefined, 'symbols')
    expect(loadDesktopSettings(window.localStorage)).toMatchObject({ symbolPath: '/cache/new.axf', rttAddress: '0x20000040' })
    expect(trackedSymbolPending.value).toBe(0)
    await vi.advanceTimersByTimeAsync(2000)
    expect(actions.upload).toHaveBeenCalledOnce()
  })

  it('rechecks a changing linker output before announcing the last version', async () => {
    const { getFile, actions } = await setup()
    await vi.advanceTimersByTimeAsync(1000)
    getFile.mockResolvedValue(new File(['end'], 'app.axf', { lastModified: 1 }))
    await vi.advanceTimersByTimeAsync(250)
    expect(trackedSymbolPending.value).toBe(0)
    await vi.advanceTimersByTimeAsync(250)
    expect(trackedSymbolPending.value).toBeGreaterThan(0)
    expect(actions.reload).not.toHaveBeenCalled()
    expect(actions.upload).not.toHaveBeenCalled()
  })

  it('continues watching the chosen browser file when identical bytes matched a backend path', async () => {
    const { actions, getFile } = await setup('local')
    await vi.advanceTimersByTimeAsync(3100)
    expect(trackedSymbolPending.value).toBeGreaterThan(0)
    getFile.mockResolvedValue(new File(['third'], 'app.axf', { lastModified: 3 }))
    await expect(reloadTrackedSymbolSource()).rejects.toThrow('changed again')
    expect(actions.upload).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(3100)
    expect(await reloadTrackedSymbolSource()).toMatchObject({ state: 'applied' })
    expect(await actions.upload.mock.calls[0]![0].text()).toBe('third')
  })

  it('withdraws a change that reverts to the loaded file', async () => {
    const { getFile } = await setup()
    await vi.advanceTimersByTimeAsync(3100)
    getFile.mockResolvedValue(new File(['old'], 'app.axf', { lastModified: 1 }))
    await vi.advanceTimersByTimeAsync(1100)
    expect(trackedSymbolPending.value).toBe(0)
  })

  it('does not replace a different source chosen while an upload is pending', async () => {
    const { actions } = await setup()
    actions.upload.mockImplementationOnce(async () => {
      saveDesktopSettings(window.localStorage, { ...loadDesktopSettings(window.localStorage), symbolPath: '/chosen.axf' })
      return { path: '/late.axf', name: 'app.axf', size: 3, sha256: 'late' }
    })
    await vi.advanceTimersByTimeAsync(3100)
    await expect(reloadTrackedSymbolSource()).rejects.toThrow('source changed')
    expect(loadDesktopSettings(window.localStorage).symbolPath).toBe('/chosen.axf')
    expect(actions.reload).not.toHaveBeenCalled()
  })

  it('reports parse failure without repeatedly stopping and reparsing unchanged bytes', async () => {
    const { actions } = await setup()
    actions.reload.mockRejectedValue(new Error('invalid AXF'))
    await vi.advanceTimersByTimeAsync(3100)
    await expect(reloadTrackedSymbolSource()).rejects.toThrow('invalid AXF')
    await vi.advanceTimersByTimeAsync(5000)
    expect(actions.reload).toHaveBeenCalledOnce()
    expect(trackedSymbolError.value).toBe('invalid AXF')
    expect(trackedSymbolPending.value).toBeGreaterThan(0)
    expect(loadDesktopSettings(window.localStorage)).toMatchObject({ symbolPath: '/cache/old.axf', rttAddress: '0x20000020' })
  })

  it('prompts for a timestamp-only rebuild without uploading or switching', async () => {
    const { actions, getFile } = await setup()
    getFile.mockResolvedValue(new File(['old'], 'app.axf', { lastModified: 2 }))
    await vi.advanceTimersByTimeAsync(3100)
    const first = trackedSymbolPending.value
    expect(first).toBeGreaterThan(0)
    await vi.advanceTimersByTimeAsync(4000)
    expect(trackedSymbolPending.value).toBe(first)
    expect(actions.upload).not.toHaveBeenCalled()
    getFile.mockResolvedValue(new File(['old'], 'app.axf', { lastModified: 3 }))
    await vi.advanceTimersByTimeAsync(3100)
    expect(trackedSymbolPending.value).toBeGreaterThan(first)
  })

  it('keeps a newer build pending when the user is loading an earlier build', async () => {
    const { actions, getFile } = await setup()
    await vi.advanceTimersByTimeAsync(3100)
    actions.reload.mockImplementationOnce(async () => {
      getFile.mockResolvedValue(new File(['next'], 'app.axf', { lastModified: 3 }))
      await vi.advanceTimersByTimeAsync(3100)
      return { state: 'applied', rtt_addr: '0x20000040' }
    })
    await reloadTrackedSymbolSource()
    expect(trackedSymbolPending.value).toBeGreaterThan(0)
    expect(actions.upload).toHaveBeenCalledOnce()
    await reloadTrackedSymbolSource()
    expect(actions.upload.mock.calls[1]![0]).toBe(await getFile())
    expect(trackedSymbolPending.value).toBe(0)
  })
})
