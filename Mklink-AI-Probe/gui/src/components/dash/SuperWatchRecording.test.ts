import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createRecordingStatus, superWatchRecordingKey } from '../../lib/recordingStatus'
import SuperWatchRecording from './SuperWatchRecording.vue'

const environment = vi.hoisted(() => ({ native: true, remote: false, pickDirectory: vi.fn() }))
vi.mock('@tauri-apps/api/core', () => ({ isTauri: () => environment.native }))
vi.mock('../../lib/runtimeEndpoint', () => ({ API_BASE: '', get IS_REMOTE() { return environment.remote } }))
vi.mock('../../lib/filePicker', () => ({ pickDirectory: environment.pickDirectory }))
beforeEach(() => {
  environment.native = true; environment.remote = false; environment.pickDirectory.mockReset()
  vi.stubGlobal('localStorage', { getItem: () => 'F:/logs', setItem: vi.fn() })
  HTMLDialogElement.prototype.showModal = vi.fn()
  HTMLDialogElement.prototype.close = vi.fn()
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); document.body.innerHTML = '' })
it('exposes recording actions without a picker and propagates backend failures without retry', async () => {
  const request = vi.fn(async (url: string) => ({ ok: !url.endsWith('/start'), status: 409, json: async () => url.endsWith('/start') ? { detail: 'Recording ownership conflict' } : { active: false, state: 'idle', samples: 123 } }))
  vi.stubGlobal('fetch', request)
  const wrapper = mount(SuperWatchRecording)
  await flushPromises()
  expect(wrapper.vm.catalog().map(action => action.name)).toContain('recording.start')
  expect(wrapper.vm.read()).not.toHaveProperty('samples')
  await expect(wrapper.vm.execute('recording.start', { directory: 'D:/logs' })).rejects.toThrow('ownership conflict')
  expect(request.mock.calls.filter(([url]) => url.endsWith('/start'))).toHaveLength(1)
  expect(environment.pickDirectory).not.toHaveBeenCalled()
  wrapper.unmount()
})
it.each(['SuperWatch', 'RTT'])('only converts %s after an explicit click and keeps the channel/path', async name => {
  let active = true
  const request = vi.fn(async (url: string) => {
    if (url.includes('/stop')) active = false
    return { ok: true, json: async () => ({ active, state: active ? 'recording' : 'completed',
      path: 'F:/logs/test-0001.jsonl', export_state: url.includes('/export') ? 'generating' : 'pending' }) }
  })
  vi.stubGlobal('fetch', request)
  const wrapper = mount(SuperWatchRecording, { props: { name, channel: 2,
    endpoint: name === 'RTT' ? '/api/dash/rtt/traffic-recording' : '/api/dash/superwatch/recording' } })
  try {
    await flushPromises()
    expect(wrapper.get('[data-testid=record-convert]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid=sw-record-toggle]').trigger('click'); await flushPromises()
    expect(request.mock.calls.some(([url]) => url.includes('/export'))).toBe(false)
    expect(wrapper.get('[data-testid=record-convert]').text()).toContain(name === 'SuperWatch' ? 'Excel' : 'TXT')
    await wrapper.get('[data-testid=record-convert]').trigger('click'); await flushPromises()
    expect(request).toHaveBeenLastCalledWith(expect.stringContaining('/export'), expect.objectContaining({
      body: JSON.stringify({ path: 'F:/logs/test-0001.jsonl', ...(name === 'RTT' ? { channel: 2 } : {}) }),
    }))
    expect(wrapper.get('[data-testid=record-convert]').attributes('disabled')).toBeDefined()
  } finally { wrapper.unmount() }
})
it.each([
  ['generating', '转换中', 'Converting'],
  ['completed', '转换完成', 'Export ready'],
  ['failed', '转换失败', 'Export failed'],
])('shows separate TXT %s status after JSONL stops', async (state, zh, en) => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({
    active: false, state: 'completed', path: 'F:/logs/demo.jsonl', samples: 3,
    export_state: state, export_path: 'F:/logs/demo.txt', export_error: state === 'failed' ? 'disk full' : '',
  }) })))
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    expect([zh, en]).toContain(wrapper.get('[data-testid="record-export-status"]').text())
    expect(wrapper.get('[data-testid="sw-record-toggle"]').attributes('disabled')).toBeUndefined()
    if (state === 'failed') expect(wrapper.text()).toContain('disk full')
    if (state === 'completed') expect(wrapper.get('[data-testid="record-export-status"]').attributes('title')).toBe('F:/logs/demo.txt')
  } finally { wrapper.unmount() }
})
it('uses one toggle, never starts recording on mount, and stops an existing recording', async () => {
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: vi.fn() })
  const request = vi.fn(async (url: string) => ({ ok: true, json: async () => ({
    active: !url.endsWith('/stop'), state: url.endsWith('/stop') ? 'completed' : 'recording', samples: 3,
  }) }))
  vi.stubGlobal('fetch', request)
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    expect(request.mock.calls.map(call => call[0])).toEqual([expect.stringContaining('/recording/status')])
    expect(wrapper.findAll('[data-testid=sw-record-toggle]')).toHaveLength(1)
    expect(wrapper.get('[data-testid=sw-record-toggle]').text()).toMatch(/停止记录|Stop recording/)
    await wrapper.get('[data-testid=sw-record-toggle]').trigger('click'); await flushPromises()
    expect(request.mock.calls.at(-1)![0]).toContain('/recording/stop')
    expect(wrapper.get('[data-testid=sw-record-toggle]').text()).toMatch(/开始记录|Start recording/)
  } finally { wrapper.unmount() }
})

it('opens the native folder picker and enables recording before any acquisition', async () => {
  environment.pickDirectory.mockResolvedValue('F:/日志')
  const request = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith('/start')
    ? { active: true, state: 'recording', samples: 0, path: 'F:/日志/log.jsonl' }
    : url.includes('/project-root/browse') ? { current: 'F:/logs', suggested: 'F:/logs', dirs: [], drives: [] } : { active: false, state: 'idle' } }))
  vi.stubGlobal('fetch', request)
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    await wrapper.get('[data-testid=sw-record-toggle]').trigger('click'); await flushPromises()
    expect(environment.pickDirectory).toHaveBeenCalledWith(expect.any(String), 'F:/logs')
    expect(HTMLDialogElement.prototype.showModal).not.toHaveBeenCalled()
    expect(request).toHaveBeenLastCalledWith(expect.stringContaining('/recording/start'), expect.objectContaining({ body: JSON.stringify({ directory: 'F:/日志' }) }))
    expect(wrapper.text()).toMatch(/等待数据|Waiting for data/)
    expect(localStorage.setItem).toHaveBeenCalledWith('mklink.superwatch.recordDirectory:F:/logs', 'F:/日志')
  } finally { wrapper.unmount() }
})

it('cancels without starting or browsing and allows retry after a native picker error', async () => {
  environment.pickDirectory.mockResolvedValueOnce(null).mockRejectedValueOnce(new Error('picker failed')).mockResolvedValue(null)
  const request = vi.fn(async () => ({ ok: true, json: async () => ({ active: false, state: 'idle' }) }))
  vi.stubGlobal('fetch', request)
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    const toggle = wrapper.get('[data-testid=sw-record-toggle]')
    await toggle.trigger('click'); await flushPromises()
    expect(request.mock.calls.filter(([url]) => String(url).endsWith('/start'))).toHaveLength(0)
    await toggle.trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('picker failed')
    expect(toggle.attributes('disabled')).toBeUndefined()
    await toggle.trigger('click'); await flushPromises()
    expect(wrapper.text()).not.toContain('picker failed')
    expect(request.mock.calls.filter(([url]) => String(url).endsWith('/start'))).toHaveLength(0)
  } finally { wrapper.unmount() }
})

it.each(['selected','cancelled','unavailable','busy','old'])('handles a local Web system folder selection (%s)', async outcome => {
  environment.native = false
  window.history.replaceState(null, '', '/')
  const request = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/choose-directory')) return {
      ok: outcome !== 'busy' && outcome !== 'old', status: outcome === 'old' ? 404 : outcome === 'busy' ? 409 : 200,
      json: async () => ({ status: outcome, path: 'F:/日志', detail: 'Picker already open' }),
    }
    return { ok: true, json: async () => url.includes('/browse') ? {current:'F:/logs',dirs:[],drives:[]} : {active:false,state:'idle'} }
  })
  vi.stubGlobal('fetch',request)
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    await wrapper.get('[data-testid=sw-record-toggle]').trigger('click')
    await flushPromises()
    const starts = request.mock.calls.filter(([url]) => url.endsWith('/start'))
    expect(request.mock.calls.filter(([url]) => url.endsWith('/choose-directory'))).toHaveLength(1)
    expect(starts).toHaveLength(outcome === 'selected' ? 1 : 0)
    if (outcome === 'selected') expect(JSON.parse(String(starts[0][1]?.body))).toEqual({directory:'F:/日志'})
    if (outcome === 'unavailable' || outcome === 'old') expect(HTMLDialogElement.prototype.showModal).toHaveBeenCalledOnce()
    else expect(HTMLDialogElement.prototype.showModal).not.toHaveBeenCalled()
    if (outcome === 'busy') expect(wrapper.text()).toContain('Picker already open')
    expect(environment.pickDirectory).not.toHaveBeenCalled()
  } finally { wrapper.unmount() }
})

it('shows a structured admission error and allows recording to be retried', async () => {
  environment.pickDirectory.mockResolvedValue('F:/logs')
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: !url.endsWith('/start'), status: 409,
    json: async () => url.endsWith('/start')
      ? { detail: { code: 'probe_not_selected', message: 'Select a probe before recording' } }
      : { active: false, state: 'idle' },
  })))
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    await wrapper.get('[data-testid=sw-record-toggle]').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('Select a probe before recording')
    expect(wrapper.text()).not.toContain('[object Object]')
    expect(wrapper.get('[data-testid=sw-record-toggle]').attributes('disabled')).toBeUndefined()
    expect(localStorage.setItem).not.toHaveBeenCalled()
  } finally { wrapper.unmount() }
})

it.each([{ native: false, remote: true }, { native: true, remote: true }])('keeps backend directory browsing for $native/$remote windows', async options => {
  Object.assign(environment, options)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ active: false, state: 'idle', current: 'F:/logs', parent: 'F:/', dirs: [], drives: [] }) })))
  const wrapper = mount(SuperWatchRecording)
  try {
    await flushPromises()
    expect(fetch).not.toHaveBeenCalledWith(expect.stringContaining('/recording/status'), undefined)
    await wrapper.get('[data-testid=sw-record-toggle]').trigger('click'); await flushPromises()
    expect(environment.pickDirectory).not.toHaveBeenCalled()
    expect(HTMLDialogElement.prototype.showModal).toHaveBeenCalledOnce()
    expect(fetch).toHaveBeenLastCalledWith(expect.stringContaining('/api/project-root/browse?path='), undefined)
  } finally { wrapper.unmount() }
})

function dashboardRecording(feed: ReturnType<typeof createRecordingStatus>, props: Record<string, unknown> = {}) {
  return mount(SuperWatchRecording, { props, global: { provide: { [superWatchRecordingKey]: feed } } })
}
const reply = (state: string, extra = {}) => Response.json({ state, active: state === 'recording', ...extra })

it('polls once per dashboard, updates hidden/late controls, and stops on last unmount', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const feed = createRecordingStatus()
  let state = 'recording'
  const request = vi.fn(async () => reply(state))
  vi.stubGlobal('fetch', request)
  const panels = Array.from({ length: 6 }, () => dashboardRecording(feed))
  try {
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(1)
    panels.push(dashboardRecording(feed))
    expect(panels.every(panel => panel.vm.read().active)).toBe(true)
    expect(request).toHaveBeenCalledTimes(1)
    panels.shift()!.unmount()
    state = 'completed'
    await vi.advanceTimersByTimeAsync(1000)
    expect(request).toHaveBeenCalledTimes(2)
    expect(panels.every(panel => panel.vm.read().state === 'completed')).toBe(true)
    while (panels.length) panels.pop()!.unmount()
    await vi.advanceTimersByTimeAsync(3000)
    expect(request).toHaveBeenCalledTimes(2)
    expect(feed.status.value.state).toBe('idle')
  } finally { panels.forEach(panel => panel.unmount()); vi.useRealTimers() }
})

it('publishes guarded actions immediately and ignores a poll that predates a shared start', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const feed = createRecordingStatus()
  let resolvePoll!: (value: Response) => void
  const request = vi.fn(async (url: string) => {
    if (url.endsWith('/export')) return reply('completed', { path: 'F:/one.mklog', export_state: 'generating' })
    return new Promise<Response>(resolve => { resolvePoll = resolve })
  })
  const guarded = vi.fn(async (url: string) => url.endsWith('/stop') ? reply('completed', { path: 'F:/one.mklog' }) : reply('recording', { samples: 42 }))
  const context = { frontendGuarded: true as const, fetch: guarded }
  vi.stubGlobal('fetch', request)
  const main = dashboardRecording(feed, { getWorkspace: () => ({ id: 'main' }) })
  const plot = dashboardRecording(feed, { getWorkspace: () => ({ id: 'plot' }) })
  const replay = dashboardRecording(feed, { disabled: true })
  try {
    await vi.advanceTimersByTimeAsync(2500)
    expect(request).toHaveBeenCalledTimes(1)
    await expect(replay.vm.execute('recording.start', { directory: 'F:/logs' }, context)).rejects.toThrow('replaying')
    expect(guarded).not.toHaveBeenCalled()
    const operation = plot.vm.execute('recording.start', { directory: 'F:/logs' }, context)
    await expect(main.vm.execute('recording.start', { directory: 'F:/wrong' })).rejects.toThrow('busy')
    await operation
    expect(guarded).toHaveBeenCalledWith('/api/dash/superwatch/recording/start', expect.objectContaining({
      body: JSON.stringify({ directory: 'F:/logs', workspace: { id: 'plot' } }),
    }))
    resolvePoll(reply('idle'))
    await flushPromises()
    expect(main.vm.read().active).toBe(true)
    expect(replay.vm.read().active).toBe(true)
    expect(main.vm.read().directory).toBe('')
    expect((await main.vm.execute('recording.refresh', {}, context)).progress.samples).toBe(42)
    expect(guarded).toHaveBeenLastCalledWith('/api/dash/superwatch/recording/status', undefined)
    await main.vm.execute('recording.stop', {}, context)
    expect(plot.vm.read().active).toBe(false)
    await plot.get('[data-testid=record-convert]').trigger('click')
    await flushPromises()
    expect(request).toHaveBeenLastCalledWith('/api/dash/superwatch/recording/export', expect.objectContaining({
      body: JSON.stringify({ path: 'F:/one.mklog', workspace: { id: 'plot' } }),
    }))
    expect(main.get('[data-testid=record-convert]').attributes('disabled')).toBeDefined()
    await vi.advanceTimersByTimeAsync(1000)
    expect(request).toHaveBeenCalledTimes(3)
    resolvePoll(reply('completed', { export_state: 'completed' }))
    await flushPromises()
    expect(main.get('[data-testid=record-export-status]').text()).toMatch(/转换完成|Export ready/)
  } finally { main.unmount(); plot.unmount(); replay.unmount(); vi.useRealTimers() }
})

it('isolates recording state by dashboard, endpoint and channel, including after a project change', async () => {
  const left = createRecordingStatus(), right = createRecordingStatus()
  let resolveOld!: (value: Response) => void
  const request = vi.fn(async () => reply('idle')).mockImplementationOnce(() => new Promise<Response>(resolve => { resolveOld = resolve }))
  vi.stubGlobal('fetch', request)
  const panels = [
    dashboardRecording(left), dashboardRecording(right),
    dashboardRecording(left, { name: 'RTT', endpoint: '/rtt', channel: 1 }),
    dashboardRecording(left, { name: 'Serial', endpoint: '/serial', channel: 2 }),
    dashboardRecording(left, { endpoint: '/other' }),
  ]
  try {
    await flushPromises()
    expect(request.mock.calls.map(call => call[0])).toEqual(['/api/dash/superwatch/recording/status',
      '/api/dash/superwatch/recording/status', '/rtt/status?channel=1', '/serial/status?channel=2', '/other/status'])
    request.mockResolvedValueOnce(reply('recording', { path: 'F:/new.mklog' }))
    left.reset()
    await flushPromises()
    resolveOld(reply('completed', { path: 'F:/old.mklog' }))
    await flushPromises()
    expect(panels[0]!.vm.read().path).toBe('F:/new.mklog')
    expect(panels.slice(1).every(panel => !panel.vm.read().active)).toBe(true)
  } finally { panels.forEach(panel => panel.unmount()) }
})

it('does not start recording in a new workspace with a pending directory selection', async () => {
  const feed = createRecordingStatus()
  let select!: (value: string) => void
  environment.pickDirectory.mockImplementation(() => new Promise<string>(resolve => { select = resolve }))
  const request = vi.fn(async () => reply('idle'))
  vi.stubGlobal('fetch', request)
  const panel = dashboardRecording(feed)
  try {
    await flushPromises()
    await panel.get('[data-testid=sw-record-toggle]').trigger('click')
    await flushPromises()
    expect(environment.pickDirectory).toHaveBeenCalledOnce()
    feed.reset()
    select('F:/old-project')
    await flushPromises()
    expect(request.mock.calls.some(([url]) => String(url).endsWith('/start'))).toBe(false)
    expect(panel.vm.read().directory).toBe('')
    expect(localStorage.setItem).not.toHaveBeenCalled()
  } finally { panel.unmount() }
})
