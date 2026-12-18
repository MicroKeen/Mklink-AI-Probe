import { provide, shallowReactive, watchPostEffect, type InjectionKey, type Ref } from 'vue'
import { API_BASE } from './runtimeEndpoint'
import { createPlotWorkerPool } from './stream/plotWorkerPool'

type StatusListener = (status: Record<string, unknown> | null) => void

/** A single request chain per workbench. Never deliver an old response to a new session. */
export function createStatusPoller(url: string) {
  const listeners = new Set<StatusListener>()
  let generation = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  async function poll(current: number) {
    let status = null
    try {
      const response = await fetch(url)
      if (response.ok) status = await response.json()
    } catch { /* Retry on the next tick. The stream can still start without status. */ }
    if (current !== generation) return
    timer = setTimeout(() => poll(current), 1_000)
    for (const listener of [...listeners]) {
      if (listeners.has(listener)) listener(status)
    }
  }
  return (listener: StatusListener) => {
    listeners.add(listener)
    if (listeners.size === 1) void poll(++generation)
    return () => {
      listeners.delete(listener)
      if (!listeners.size) {
        generation++
        clearTimeout(timer)
      }
    }
  }
}

type CapturePanel = {
  id: string
  active: () => boolean
  replay: () => boolean
  controls: HTMLElement
  row: HTMLElement
  more: HTMLButtonElement
  setPaused: (paused: boolean) => void
}

type Capture = {
  openDecoder: ReturnType<typeof createPlotWorkerPool>
  subscribeStatus: ReturnType<typeof createStatusPoller>
  intervalDraft: string | null
  register: (panel: CapturePanel) => () => void
  pause: (paused: boolean) => void
  paused: () => boolean
  stopped: (id: string) => void
}

export const workbenchCaptureKey: InjectionKey<Capture> = Symbol('workbenchCapture')

// Keep one live command target per workbench. Move the original bound controls
// so validation, operator headers and shared-stop confirmation have one path.
export function provideWorkbenchCapture(host: Ref<HTMLElement | null>, reading: Ref<string>) {
  const panels = shallowReactive(new Set<CapturePanel>())
  const menus = shallowReactive(new Map<string, HTMLElement>())
  let owner: CapturePanel | undefined
  let paused = false
  watchPostEffect(() => {
    const live = [...panels].filter(panel => panel.active() && !panel.replay())
    const next = reading.value ? live.find(panel => panel.id === reading.value) : live[0]
    if (next !== owner && owner) owner.controls.remove()
    owner = next
    for (const panel of panels) {
      const target = panel.replay() ? panel.row : panel === owner ? host.value : null
      if (target && panel.controls.parentElement !== target) {
        if (target === host.value && capture.intervalDraft !== null) {
          panel.controls.querySelector<HTMLInputElement>('#interval-input')!.value = capture.intervalDraft
        }
        target.prepend(panel.controls)
      } else if (!target) panel.controls.remove()
      const menu = menus.get(panel.id) ?? panel.row
      if (panel.more.parentElement !== menu) menu.append(panel.more)
    }
    if (!panels.size) {
      paused = false
      capture.intervalDraft = null
    }
  })
  const capture: Capture = {
    openDecoder: createPlotWorkerPool(),
    subscribeStatus: createStatusPoller(API_BASE + '/api/dash/superwatch/status'),
    intervalDraft: null,
    register(panel) {
      panels.add(panel)
      return () => {
        panels.delete(panel)
        panel.controls.remove()
        panel.more.remove()
      }
    },
    pause(value) {
      paused = value
      for (const panel of panels) if (!panel.replay()) panel.setPaused(value)
    },
    paused: () => paused,
    stopped(id) { if (owner?.id === id) paused = false },
  }
  provide(workbenchCaptureKey, capture)
  return (id: string, el: unknown) => {
    if (el instanceof HTMLElement) menus.set(id, el)
    else menus.delete(id)
  }
}
