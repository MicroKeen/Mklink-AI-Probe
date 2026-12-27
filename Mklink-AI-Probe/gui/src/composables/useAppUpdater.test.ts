import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const updaterMocks = vi.hoisted(() => ({
  check: vi.fn(),
  isTauri: vi.fn(),
  invoke: vi.fn(),
  relaunch: vi.fn(),
  reserve: vi.fn(),
  release: vi.fn(),
  prepare: vi.fn(),
}))

vi.mock('@tauri-apps/api/core', () => ({ isTauri: updaterMocks.isTauri, invoke: updaterMocks.invoke }))
vi.mock('@tauri-apps/plugin-updater', () => ({ check: updaterMocks.check }))
vi.mock('@tauri-apps/plugin-process', () => ({ relaunch: updaterMocks.relaunch }))
vi.mock('../lib/updateCoordination', () => ({ reserveHostUpdate: updaterMocks.reserve, prepareDesktopOverwrite: updaterMocks.prepare }))

import { useAppUpdater } from './useAppUpdater'

function update(version = '0.2.0') {
  return {
    version,
    close: vi.fn(),
    download: vi.fn(async (onEvent?: (event: unknown) => void) => {
      onEvent?.({ event: 'Started', data: { contentLength: 100 } })
      onEvent?.({ event: 'Progress', data: { chunkLength: 40 } })
      onEvent?.({ event: 'Progress', data: { chunkLength: 60 } })
      onEvent?.({ event: 'Finished' })
    }),
    install: vi.fn(async () => undefined),
  }
}

describe('useAppUpdater', () => {
  afterEach(() => vi.useRealTimers())
  beforeEach(() => {
    updaterMocks.prepare.mockReset().mockResolvedValue(undefined)
    updaterMocks.check.mockReset()
    updaterMocks.isTauri.mockReset()
    updaterMocks.invoke.mockReset()
    updaterMocks.relaunch.mockReset()
    updaterMocks.reserve.mockReset().mockResolvedValue(updaterMocks.release)
    updaterMocks.release.mockReset().mockResolvedValue(undefined)
  })

  it.each(['match', 'damaged', 'other', 'oversized', 'signature', 'different release', 'offline'])('chooses a verified installer for %s', async scenario => {
    const id = 'b'.repeat(64)
    const target = 'windows-x86_64-delta-' + id
    const full = { ...update(), rawJson: { platforms: {
      'windows-x86_64': { size: 300 },
      [target]: { size: scenario === 'oversized' ? 300 : 10 },
    } } }
    const delta = update(scenario === 'different release' ? '0.3.0' : full.version)
    updaterMocks.isTauri.mockReturnValue(true)
    updaterMocks.invoke.mockResolvedValue(scenario === 'damaged' ? null : scenario === 'other' ? 'c'.repeat(64) : id)
    updaterMocks.check.mockResolvedValueOnce(full)
    if (scenario === 'offline') updaterMocks.check.mockRejectedValueOnce(new Error('offline'))
    else updaterMocks.check.mockResolvedValueOnce(delta)
    if (scenario === 'signature') delta.download.mockRejectedValueOnce(new Error('signature verification failed'))
    const updater = useAppUpdater()
    await updater.checkForUpdates()
    expect(updaterMocks.invoke).not.toHaveBeenCalled()
    await updater.installAndRelaunch()
    expect(updaterMocks.invoke).toHaveBeenCalledWith('desktop_update_base')
    expect(updaterMocks.check).toHaveBeenCalledTimes(['damaged', 'other', 'oversized'].includes(scenario) ? 1 : 2)
    if (scenario === 'match') expect(updaterMocks.check).toHaveBeenLastCalledWith({ target, timeout: 8000 })
    expect(delta.install).toHaveBeenCalledTimes(scenario === 'match' ? 1 : 0)
    expect(full.download).toHaveBeenCalledTimes(scenario === 'match' ? 0 : 1)
    expect(full.install).toHaveBeenCalledTimes(scenario === 'match' ? 0 : 1)
    expect(updaterMocks.release).toHaveBeenCalledOnce()
  })

  it('does nothing outside the Tauri desktop runtime', async () => {
    updaterMocks.isTauri.mockReturnValue(false)
    const updater = useAppUpdater()

    await updater.checkForUpdates()

    expect(updaterMocks.check).not.toHaveBeenCalled()
    expect(updater.state.value).toBe('idle')
  })

  it('checks only metadata until the user chooses to download and install', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    updaterMocks.check.mockResolvedValue(available)
    const updater = useAppUpdater()

    await updater.checkForUpdates()

    expect(updaterMocks.check).toHaveBeenCalledOnce()
    expect(available.download).not.toHaveBeenCalled()
    expect(available.install).not.toHaveBeenCalled()
    expect(updater.state.value).toBe('available')
    expect(updaterMocks.prepare).not.toHaveBeenCalled()
    await Promise.all([updater.installAndRelaunch(), updater.installAndRelaunch()])
    expect(available.install).toHaveBeenCalledOnce()
    expect(available.download).toHaveBeenCalledOnce()
    expect(updater.state.value).toBe('installing')
    expect(updater.version.value).toBe('0.2.0')
    expect(updater.progress.value).toBe(1)
    expect(available.download).toHaveBeenCalledBefore(updaterMocks.prepare)
    expect(updaterMocks.reserve).toHaveBeenCalledBefore(updaterMocks.prepare)
    expect(updaterMocks.prepare).toHaveBeenCalledBefore(available.install)
    expect(updaterMocks.prepare).toHaveBeenCalledOnce()
  })

  it('can retry after a network failure', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    updaterMocks.check.mockRejectedValueOnce(new Error('network unavailable'))
    const available = update()
    updaterMocks.check.mockResolvedValueOnce(available)
    const updater = useAppUpdater()

    await updater.checkForUpdates()
    expect(updater.state.value).toBe('error')
    expect(updater.error.value).toBe('network unavailable')

    await updater.retry()
    expect(updater.state.value).toBe('available')
    expect(updater.error.value).toBe('')
  })

  it('installs the downloaded update and relaunches after explicit confirmation', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    updaterMocks.check.mockResolvedValue(available)
    const updater = useAppUpdater()
    await updater.checkForUpdates()

    await updater.installAndRelaunch()

    expect(available.install).toHaveBeenCalledOnce()
    expect(updaterMocks.relaunch).toHaveBeenCalledOnce()
    expect(updater.state.value).toBe('installing')
  })

  it('explains a missing platform and allows a later supported update', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    updaterMocks.check.mockRejectedValueOnce('None of the fallback platforms `["darwin-aarch64-app", "darwin-aarch64"]` were found in the response `platforms` object')
    const updater = useAppUpdater()
    await updater.checkForUpdates()
    expect(updater.state.value).toBe('unavailable')
    expect(updater.error.value).toBe('')
    await updater.installAndRelaunch()
    expect(updaterMocks.relaunch).not.toHaveBeenCalled()
    updaterMocks.check.mockResolvedValueOnce(update())
    await updater.retry()
    expect(updater.state.value).toBe('available')
  })

  it('requires restart after install succeeded, without downloading or installing twice', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    updaterMocks.check.mockResolvedValue(available)
    updaterMocks.relaunch.mockRejectedValueOnce(new Error('restart denied'))
    const updater = useAppUpdater()
    await updater.checkForUpdates()
    await updater.installAndRelaunch()
    expect(updater.state.value).toBe('restart-required')
    await updater.retry()
    expect(updaterMocks.check).toHaveBeenCalledOnce()
    await updater.installAndRelaunch()
    expect(available.install).toHaveBeenCalledOnce()
    expect(updaterMocks.relaunch).toHaveBeenCalledTimes(2)
  })

  it('one click waits for firmware or an installer, ignoring repeated clicks and update checks', async () => {
    vi.useFakeTimers()
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    updaterMocks.check.mockResolvedValue(available)
    updaterMocks.reserve.mockResolvedValueOnce(undefined)
    const updater = useAppUpdater()
    await updater.checkForUpdates()
    const pending = updater.installAndRelaunch()
    await vi.advanceTimersByTimeAsync(0)
    expect(updater.state.value).toBe('waiting')
    expect(available.install).not.toHaveBeenCalled()
    expect(updaterMocks.relaunch).not.toHaveBeenCalled()
    await updater.installAndRelaunch()
    await updater.retry()
    await vi.advanceTimersByTimeAsync(1000)
    await pending
    expect(available.install).toHaveBeenCalledOnce()
    expect(available.download).toHaveBeenCalledOnce()
    expect(updaterMocks.release).toHaveBeenCalledOnce()
  })

  it('can cancel a wait before the local firmware update ends and releases admission on install failure', async () => {
    vi.useFakeTimers()
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    available.install.mockRejectedValueOnce(new Error('installer failed'))
    updaterMocks.check.mockResolvedValue(available)
    let idle = false
    const updater = useAppUpdater(() => idle)
    await updater.checkForUpdates()
    const pending = updater.installAndRelaunch()
    await vi.advanceTimersByTimeAsync(0)
    expect(updaterMocks.reserve).not.toHaveBeenCalled()
    updater.cancelQueuedInstall()
    idle = true
    await vi.advanceTimersByTimeAsync(1000)
    await pending
    expect(available.install).not.toHaveBeenCalled()
    await updater.installAndRelaunch()
    expect(updater.state.value).toBe('error')
    expect(updaterMocks.release).toHaveBeenCalledOnce()
    expect(updaterMocks.relaunch).not.toHaveBeenCalled()
  })

  it('releases the install lock and reports a cleanup failure before overwrite', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    updaterMocks.check.mockResolvedValue(available)
    updaterMocks.prepare.mockRejectedValueOnce(new Error('Old backend still running'))
    const updater = useAppUpdater()
    await updater.checkForUpdates()
    await updater.installAndRelaunch()
    expect(available.install).not.toHaveBeenCalled()
    expect(updaterMocks.relaunch).not.toHaveBeenCalled()
    expect(updaterMocks.release).toHaveBeenCalledOnce()
    expect(updater.error.value).toContain('Old backend')
  })

  it('keeps signature and download failures as errors', async () => {
    updaterMocks.isTauri.mockReturnValue(true)
    const available = update()
    available.download.mockRejectedValueOnce(new Error('signature verification failed'))
    updaterMocks.check.mockResolvedValueOnce(available)
    const updater = useAppUpdater()
    await updater.checkForUpdates()
    await updater.installAndRelaunch()
    expect(updater.state.value).toBe('error')
    expect(updater.error.value).toContain('signature')
    expect(updaterMocks.prepare).not.toHaveBeenCalled()
    await updater.installAndRelaunch()
    expect(available.install).not.toHaveBeenCalled()
  })
})
