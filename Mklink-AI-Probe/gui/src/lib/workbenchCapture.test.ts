import { afterEach, expect, it, vi } from 'vitest'
import { createStatusPoller } from './workbenchCapture'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('polls once for all six plots, recovers from a failed request and stops with the last plot', async () => {
  vi.useFakeTimers()
  const fetch = vi.fn().mockRejectedValueOnce(new Error('offline'))
    .mockImplementation(async () => Response.json({ state: 'running' }))
  vi.stubGlobal('fetch', fetch)
  const subscribe = createStatusPoller('/status')
  const listeners = Array.from({ length: 6 }, () => vi.fn())
  const stop = listeners.map(listener => subscribe(listener))
  await vi.advanceTimersByTimeAsync(0)
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenCalledWith('/status')
  for (const listener of listeners) expect(listener).toHaveBeenCalledWith(null)
  stop[0]!()
  await vi.advanceTimersByTimeAsync(1000)
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(listeners[0]).toHaveBeenCalledTimes(1)
  for (const listener of listeners.slice(1)) expect(listener).toHaveBeenLastCalledWith({ state: 'running' })
  for (const unsubscribe of stop.slice(1)) unsubscribe()
  await vi.advanceTimersByTimeAsync(3000)
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('ignores a stale in-flight response after switching workbenches', async () => {
  vi.useFakeTimers()
  let resolve!: (response: Response) => void
  const fetch = vi.fn().mockReturnValueOnce(new Promise<Response>(done => { resolve = done }))
    .mockImplementation(async () => Response.json({ state: 'stopped' }))
  vi.stubGlobal('fetch', fetch)
  const subscribe = createStatusPoller('/status')
  const previous = vi.fn(), next = vi.fn()
  subscribe(previous)()
  const stop = subscribe(next)
  resolve(Response.json({ state: 'running' }))
  await vi.advanceTimersByTimeAsync(0)
  expect(previous).not.toHaveBeenCalled()
  expect(next).toHaveBeenCalledTimes(1)
  expect(next).toHaveBeenCalledWith({ state: 'stopped' })
  stop()
})
