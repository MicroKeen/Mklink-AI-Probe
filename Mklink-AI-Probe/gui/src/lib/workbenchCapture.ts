import { provide, shallowReactive, watchPostEffect, type InjectionKey, type Ref } from 'vue'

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
