import { displayError, requestError } from '../lib/requestError'
import type { SemanticExecutionContext } from '../lib/frontendControl'
import { ref, shallowRef } from 'vue'
import { API_BASE } from '../lib/runtimeEndpoint'

type Section = { revision: string; [key: string]: any }
type Profile = { path: string; available?: boolean; error: string; missing: string[]; viewer: Section; layout: Section }
const profile = shallowRef<Profile | null>(null)
const error = ref(''), saving = ref(false)
let queue: Promise<unknown> = Promise.resolve(), pending = 0
let loading: symbol | null = null
let switching = false
let stagedLayout: { path: string; value: Record<string, unknown> } | null = null
let layoutTimer: ReturnType<typeof setTimeout> | undefined

function applyViewer() {
  if (profile.value?.path && profile.value.available !== false)
    (window as any).__waveformViewers?.SuperWatch?.setProfilePreferences?.(profile.value.viewer.viewer, profile.value.path)
}

async function load() {
  if (switching || loading || pending || stagedLayout) return
  const request = loading = Symbol()
  try {
    const response = await fetch(API_BASE + '/api/dash/superwatch/profile')
    const data = await response.json()
    if (request !== loading) return
    if (!response.ok) throw new Error(requestError(data.detail, response.status, 'SuperWatch'))
    if (typeof data.path !== 'string' || !data.viewer?.revision || !data.layout?.revision) return
    if (pending || stagedLayout) return // A GET started before a local edit must not overwrite that edit.
    const old = profile.value
    profile.value = data
    error.value = displayError(data.error)
    if (old?.path !== data.path || old?.viewer.revision !== data.viewer.revision
        || old?.viewer.viewer.interval !== data.viewer.viewer.interval) applyViewer()
    if (old?.path !== data.path)
      window.dispatchEvent(new CustomEvent('mklink:watch-profile-loaded'))
  } catch (e) { if (request === loading) error.value = displayError(e) }
  finally { if (request === loading) loading = null }
}

function save(section: 'viewer' | 'layout', value: Record<string, unknown>, context?: SemanticExecutionContext): Promise<void> {
  if (switching) return Promise.reject(new Error('AXF / ELF 切换中，请稍后保存 / Wait for symbols to finish loading'))
  const current = profile.value
  if (!current?.path || current.available === false) return Promise.resolve()
  const snapshot = JSON.parse(JSON.stringify(value))
  if (JSON.stringify(snapshot) === JSON.stringify(current[section][section])) return Promise.resolve()
  pending++; saving.value = true
  const operation = queue.then(async () => {
    if (profile.value?.path !== current.path) throw new Error('AXF/ELF changed before settings were saved; reload settings')
    const body = JSON.stringify({ section, value: snapshot, revision: profile.value[section].revision })
    const response = await (context?.fetch || fetch)(API_BASE + '/api/dash/superwatch/profile', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body, keepalive: new TextEncoder().encode(body).length < 60000,
    })
    const data = await response.json()
    if (!response.ok) throw new Error(requestError(data.detail, response.status, 'SuperWatch'))
    if (profile.value?.path === current.path) {
      profile.value = { ...profile.value, [section]: data }
      error.value = ''
    }
  }).catch(e => { error.value = displayError(e) }).finally(() => { pending--; saving.value = pending > 0 || !!stagedLayout })
  queue = operation
  return operation
}

function flushLayout() {
  clearTimeout(layoutTimer)
  const staged = stagedLayout
  stagedLayout = null
  if (staged && staged.path === profile.value?.path) void save('layout', staged.value)
  saving.value = pending > 0
}

function scheduleLayout(value: Record<string, unknown>) {
  if (switching || !profile.value?.path || profile.value.available === false) return
  if (JSON.stringify(value) === JSON.stringify(profile.value.layout.layout)) return
  stagedLayout = { path: profile.value.path, value: JSON.parse(JSON.stringify(value)) }
  saving.value = true
  clearTimeout(layoutTimer)
  layoutTimer = setTimeout(flushLayout, 250)
}

// Finish edits against the old source. Ignore transient resize/preference
// notifications during parsing and invalidate any in-flight old profile GET.
export async function switchWatchProfile<T>(activate: () => Promise<T>): Promise<T> {
  if (switching) throw new Error('A symbol switch is already in progress')
  const flushed = flushWatchProfile()
  switching = true
  loading = null
  let result: T
  try {
    await flushed
    result = await activate()
  } finally {
    switching = false
  }
  await load()
  return result
}

export async function flushWatchProfile() {
  ;(window as any).__waveformViewers?.SuperWatch?.flushPreferences?.()
  flushLayout()
  await queue
}

if (typeof window !== 'undefined') {
  window.addEventListener('mklink:viewer-preferences', event => {
    if (!switching) void save('viewer', (event as CustomEvent).detail)
  })
  window.addEventListener('mklink:watch-viewer-ready', applyViewer)
  window.addEventListener('pagehide', () => { void flushWatchProfile() })
}

export function useWatchProfile() { return { profile, error, saving, load, save, scheduleLayout } }
