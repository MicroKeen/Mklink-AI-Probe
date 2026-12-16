import { displayError, requestError } from '../lib/requestError'
import { ref } from 'vue'
import { API_BASE } from '../lib/runtimeEndpoint'
export interface Section { id: string; name: string; collapsed: boolean; height: number }
export interface SignalStyle { order?: number; alias: string; emphasis: boolean; group: string; pane: string; renderMode?: 'line' | 'points'; formula?: string; color?: string }
export interface WatchWorkspace { version: 2; defaultGroup?: string; groups: Section[]; panes: Section[]; signals: Record<string, SignalStyle>; peripheralFavorites?: Record<string, string[]> }
const empty = (): WatchWorkspace => ({ version: 2, groups: [{ id: 'main', name: '默认分组', collapsed: false, height: 240 }], panes: [{ id: 'main', name: '默认分组', collapsed: false, height: 240 }], signals: {} })
const workspace = ref<WatchWorkspace>(empty())
const error = ref(''), busy = ref(false), ready = ref(false)
let revision = '', loading: Promise<void> | null = null
function publish() {
  const snapshot = JSON.parse(JSON.stringify(workspace.value))
  ;(window as any).__MKLINK_WATCH_WORKSPACE__ = snapshot
  for (const [key, viewer] of Object.entries((window as any).__waveformViewers || {})) {
    const instance = viewer as { mode?: string; setWorkspace?: (value: WatchWorkspace) => void }
    if (key === 'SuperWatch' || instance.mode === 'SuperWatch') instance.setWorkspace?.(snapshot)
  }
}
async function request(options?: RequestInit) {
  const response = await fetch(`${API_BASE}/api/dash/superwatch/workspace`, options)
  const data = await response.json()
  if (!response.ok) throw new Error(requestError(data.detail, response.status, 'SuperWatch'))
  if (data.workspace?.version !== 2 || !Array.isArray(data.workspace.groups) || !Array.isArray(data.workspace.panes) || !data.workspace.panes.length || !data.workspace.signals || typeof data.revision !== 'string') throw new Error('Invalid workspace response')
  return data
}
async function load() {
  if (busy.value) return
  if (loading) return loading
  loading = (async () => {
    try {
      const data = await request()
      workspace.value = data.workspace; revision = data.revision; ready.value = true; error.value = ''; publish()
    } catch (e) { error.value = displayError(e); ready.value = false }
    finally { loading = null }
  })()
  return loading
}
let writeQueue: Promise<unknown> = Promise.resolve()
let pendingWrites = 0
function update(change: (value: WatchWorkspace) => void): Promise<boolean> {
  pendingWrites++; busy.value = true
  const operation = writeQueue.then(async () => {
    if (loading) await loading
    if (!ready.value) return false
    try {
      const next = JSON.parse(JSON.stringify(workspace.value)) as WatchWorkspace
      change(next)
      const data = await request({ method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ workspace: next, revision }) })
      workspace.value = data.workspace; revision = data.revision; error.value = ''; publish()
      return true
    } catch (e) { error.value = displayError(e); return false }
  }).finally(() => { pendingWrites--; busy.value = pendingWrites > 0 })
  writeQueue = operation
  return operation
}

function style(path: string): SignalStyle {
  return workspace.value.signals[path] || { alias: '', emphasis: false, group: workspace.value.defaultGroup || workspace.value.groups[0]?.id || 'main', pane: workspace.value.defaultGroup || workspace.value.groups[0]?.id || 'main', renderMode: 'line' }
}
function curveColor(path: string, viewerId: string | null = 'SuperWatch'): string | undefined {
  const viewers: Record<string, { mode?: string; getChannelColor?: (name: string) => string | undefined }> = (window as any).__waveformViewers || {}
  if (viewerId !== null) return viewers[viewerId]?.getChannelColor?.(path) || style(path).color
  // A standalone variable list can accompany several plots with panel-local colors.
  const colors = new Set<string>()
  for (const viewer of Object.values(viewers)) {
    const color = viewer.mode === 'SuperWatch' && viewer.getChannelColor?.(path)
    if (color) colors.add(color.toLowerCase())
  }
  return colors.size === 1 ? [...colors][0] : style(path).color
}
function setStyle(paths: string[], patch: Partial<SignalStyle>) {
  return update(w => { for (const path of paths) w.signals[path] = { ...style(path), ...patch, ...(patch.group !== undefined ? {pane: patch.group} : {}) } })
}
function merge(group: string) {
  return update(w => {
    const target = w.defaultGroup || w.groups[0].id
    if (group === target) return
    for (const signal of Object.values(w.signals)) {
      if (signal.group === group) { signal.group = target; signal.pane = target }
    }
    w.groups = w.groups.filter(item => item.id !== group)
  })
}
function imported(event: Event) {
  const data = (event as CustomEvent).detail
  if (data?.version === 1 || data?.version === 2) void update(w => Object.assign(w, data))
}
if (typeof window !== 'undefined') window.addEventListener('mklink:workspace-import', imported)
if (typeof window !== 'undefined') window.addEventListener('mklink:watch-profile-loaded', () => { void load() })
export function useWatchWorkspace() { return { workspace, error, busy, ready, load, update, style, curveColor, setStyle, merge } }

if (typeof window !== 'undefined') window.addEventListener('mklink:workspace-merge', event => {
  const group = (event as CustomEvent).detail?.group
  if (typeof group === 'string') void merge(group)
})

if (typeof window !== 'undefined') window.addEventListener('mklink:workspace-split', event => {
  const path = (event as CustomEvent).detail?.path
  if (typeof path !== 'string') return
  void update(w => {
    const id = crypto.randomUUID()
    w.groups.push({id, name: style(path).alias || path, collapsed: false, height: 200})
    w.signals[path] = {...style(path), group: id, pane: id}
  })
})

if (typeof window !== 'undefined') window.addEventListener('mklink:workspace-resize', event => {
  const panes = (event as CustomEvent).detail
  if (Array.isArray(panes)) void update(w => { for (const pane of panes) { const group=w.groups.find(g=>g.id===pane.id); if(group) group.height=pane.height } })
})
