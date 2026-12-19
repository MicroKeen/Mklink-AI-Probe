import { onBeforeUnmount, onMounted, reactive, ref, watch, type Ref } from 'vue'

export type Placement = 'auto' | 'open' | 'closed'
export type Region = 'navigation' | 'dashboard' | 'signals'
export const scales = [90, 100, 110, 125] as const
type Preferences = Record<Region, Placement> & {
  density: 'normal' | 'compact'
  scale: typeof scales[number]
  linkTime: boolean
  catalogReset: number
}
const key = 'mklink.display.v1'
const defaults: Preferences = { density: 'normal', scale: 100, linkTime: false, navigation: 'auto', dashboard: 'auto', signals: 'auto', catalogReset: 0 }

export function parseDisplay(raw: string | null): Preferences {
  const value = { ...defaults }
  try {
    const input = JSON.parse(raw || '{}')
    if (input.density === 'compact') value.density = 'compact'
    value.linkTime = input.linkTime === true
    if (Number.isSafeInteger(input.catalogReset) && input.catalogReset > 0) value.catalogReset = input.catalogReset
    if (scales.includes(input.scale)) value.scale = input.scale
    for (const name of ['navigation', 'dashboard', 'signals'] as const) {
      if (input[name] === 'open' || input[name] === 'closed') value[name] = input[name]
    }
  } catch { /* Missing or invalid preferences never block startup. */ }
  return value
}

export const display = reactive<Preferences>({ ...defaults })
export function resetDisplay() {
  // Invalidate old widths even for dashboards and embedded panels that haven't mounted yet.
  Object.assign(display, defaults, { catalogReset: display.catalogReset + 1 })
}
export function useDisplayLayout() {
  try { Object.assign(display, parseDisplay(localStorage.getItem(key))) } catch { Object.assign(display, defaults) }
  watch(display, value => {
    const root = document.documentElement
    root.dataset.density = value.density
    root.style.setProperty('--ui-scale', String(value.scale / 100))
    try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* Session only. */ }
  }, { immediate: true })
}

// CSS layout pixels already account for OS scaling, user zoom and docked panes.
export function needsCollapse(size: number, needed: number, collapsed: boolean) {
  return size > 0 && size < needed + (collapsed ? 32 : 0)
}

export function useNarrow(element: Ref<HTMLElement | null | undefined>, minimum: number) {
  const narrow = ref(false)
  let observer: ResizeObserver | undefined
  onMounted(() => {
    const box = element.value
    if (!box) return
    observer = new ResizeObserver(() => {
      if (box.clientWidth) narrow.value = needsCollapse(box.clientWidth, minimum, narrow.value)
    })
    observer.observe(box)
  })
  onBeforeUnmount(() => observer?.disconnect())
  return narrow
}
