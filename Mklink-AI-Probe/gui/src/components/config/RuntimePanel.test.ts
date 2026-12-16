import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import RuntimePanel from './RuntimePanel.vue'
import { setLanguage } from '../../composables/useLanguage'

const bindProbe = vi.hoisted(() => vi.fn())
const refreshDeviceStatus = vi.hoisted(() => vi.fn().mockResolvedValue({ connected: false }))
vi.mock('../../composables/useMklinkApi', () => ({ useMklinkApi: () => ({ bindProbe, refreshStatus: refreshDeviceStatus }) }))

// Text assertions use Chinese regardless of a host's persisted language.
beforeEach(() => setLanguage('zh'))
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); refreshDeviceStatus.mockClear() })

it('keeps UART stop available during a target job and preserves subscriber protection', async () => {
  const payload = {
    probe_id: 'test', status: 'present', connected: true, busy: true, project_root: '.',
    probe: null, clients: [], operation: null, last_operation: null,
    streams: [
      { name: 'vofa', running: true, subscribers: 0 },
      { name: 'serial', running: true, subscribers: 0 },
      { name: 'modbus', running: true, subscribers: 1 },
    ],
  }
  const fetch = vi.fn(async () => ({ ok: true, json: async () => payload }))
  vi.stubGlobal('fetch', fetch)
  vi.stubGlobal('confirm', vi.fn(() => true))
  const wrapper = mount(RuntimePanel)
  await flushPromises()
  const stops = wrapper.findAll('button').filter(button => button.text().includes('停止采集'))
  expect(stops).toHaveLength(3)
  expect(stops.map(button => button.attributes('disabled') !== undefined)).toEqual([true, false, true])
  await stops[1]!.trigger('click')
  await flushPromises()
  const mutation = vi.mocked(globalThis.fetch).mock.calls.find(([url]) => String(url).endsWith('/stop-acquisition'))!
  expect(JSON.parse(mutation[1]!.body as string)).toEqual({ stream: 'serial', confirm: true })
  wrapper.unmount()
})

it('shows client ownership, blocks subscribed capture stop and ends only the chosen session', async () => {
  const payload = {
    probe_id: 'test-probe', status: 'present', connected: true, busy: false, project_root: 'test-project',
    probe: { alias: '测试板', port: 'COM10' }, operation: { path: '/api/device/read-memory', client: 'AI test' },
    clients: [{ id: 'public-handle', name: 'AI test', kind: 'mcp', streams: ['rtt'], expires_in: 100 }],
    streams: [{ name: 'rtt', running: true, subscribers: 1 }], last_operation: null,
  }
  const fetch = vi.fn().mockImplementation(async () => ({ ok: true, json: async () => payload }))
  vi.stubGlobal('fetch', fetch)
  vi.stubGlobal('confirm', vi.fn(() => true))
  const wrapper = mount(RuntimePanel)
  await flushPromises()
  expect(wrapper.text()).toContain('测试板')
  expect(wrapper.get('[data-testid=runtime-operation]').text()).toContain('AI test')
  const stop = wrapper.findAll('button').find(button => button.text().includes('停止采集'))!
  expect(stop.attributes('disabled')).toBeDefined()
  const detach = wrapper.findAll('button').find(button => button.text().includes('结束会话'))!
  await detach.trigger('click')
  await flushPromises()
  const mutation = fetch.mock.calls.find(([url]) => String(url).endsWith('/detach-client'))!
  expect(JSON.parse(mutation[1].body)).toEqual({ client_id: 'public-handle', confirm: true })
  expect(fetch.mock.calls.some(([url]) => String(url).endsWith('/release-device'))).toBe(false)
  wrapper.unmount()
})

it('surfaces backend refusal without claiming that a release succeeded', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url) => ({
    ok: !String(url).endsWith('/release-device'),
    json: async () => String(url).endsWith('/release-device') ? { detail: 'Other clients are attached' } : {
      probe_id: 'test', status: 'present', connected: true, busy: false, clients: [], streams: [],
      project_root: '.', operation: null, probe: null,
    },
  })))
  vi.stubGlobal('confirm', vi.fn(() => true))
  const wrapper = mount(RuntimePanel)
  await flushPromises()
  await wrapper.get('[data-testid=runtime-release]').trigger('click')
  await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('Other clients')
  expect(refreshDeviceStatus).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('updates shared device status immediately after releasing from the management panel', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({
    probe_id: 'test', status: 'present', connected: false, busy: false, clients: [], streams: [],
    project_root: '.', operation: null, probe: null,
  }) })))
  vi.stubGlobal('confirm', vi.fn(() => true))
  const wrapper = mount(RuntimePanel)
  await flushPromises()
  await wrapper.get('[data-testid=runtime-release]').trigger('click')
  await flushPromises()
  expect(refreshDeviceStatus).toHaveBeenCalledOnce()
  expect(wrapper.get('[data-testid=runtime-presence]').text()).toContain('已释放')
  wrapper.unmount()
})


it('saves the bound probe alias and keeps edits through status refresh', async () => {
  const payload = { probe_id: 'bound-probe', status: 'present', connected: false, busy: false,
    probe: { alias: 'Old name', port: 'COM10', identity_stable: true },
    clients: [], streams: [], project_root: '.', operation: null }
  const fetch = vi.fn(async (url, options) => {
    if (String(url).endsWith('/alias')) payload.probe.alias = JSON.parse(options.body).alias
    return { ok: true, json: async () => structuredClone(payload) }
  })
  vi.stubGlobal('fetch', fetch)
  const wrapper = mount(RuntimePanel)
  await flushPromises()
  await wrapper.get('[data-testid="probe-alias"]').setValue('My board')
  await wrapper.findAll('button').find(button => button.text() === '刷新状态')!.trigger('click')
  await flushPromises()
  expect((wrapper.get('[data-testid="probe-alias"]').element as HTMLInputElement).value).toBe('My board')
  await wrapper.get('[data-testid="save-probe-alias"]').trigger('click')
  await flushPromises()
  const mutation = fetch.mock.calls.find(([url]) => String(url).endsWith('/alias'))!
  expect(JSON.parse(mutation[1].body)).toEqual({ probe: 'bound-probe', alias: 'My board' })
  expect(wrapper.text()).toContain('别名已保存')
  wrapper.unmount()
})


it('keeps diagnostic export available when backend status cannot be read', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
  const wrapper = mount(RuntimePanel)
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('请检查后台和网络连接')
  expect(wrapper.get('[data-testid="export-diagnostics"]').attributes('disabled')).toBeUndefined()
  wrapper.unmount()
})

it.each([false, true])('uses the bound generation to toggle sleep access only on click (atomic=%s)', async atomic => {
  const status = { probe_id: 'bound', device_generation: 7, status: 'present', connected: true,
    busy: false, clients: [], streams: [], project_root: '.', sleep_access_supported: true,
    sleep_access_enabled: false, sleep_access_atomic: false }
  const fetch = vi.fn(async (url, init?: RequestInit) => {
    if (String(url).endsWith('/sleep-debug')) {
      expect(init?.headers).toMatchObject({ 'X-MKLink-Probe': 'bound', 'X-MKLink-Device-Generation': '7' })
      status.sleep_access_enabled = JSON.parse(String(init?.body)).enabled
      status.sleep_access_atomic = status.sleep_access_enabled && atomic
      return { ok: true, json: async () => ({ enabled: status.sleep_access_enabled }) }
    }
    return { ok: true, json: async () => structuredClone(status) }
  })
  vi.stubGlobal('fetch', fetch)
  const panel = mount(RuntimePanel)
  await flushPromises()
  const toggle = panel.get('[data-testid=sleep-access]')
  expect(toggle.attributes('aria-pressed')).toBe('false')
  expect(fetch.mock.calls.every(([, init]) => !init?.method)).toBe(true)
  await toggle.trigger('click'); await flushPromises()
  expect(toggle.attributes('aria-pressed')).toBe('true')
  await toggle.trigger('click'); await flushPromises()
  expect(toggle.attributes('aria-pressed')).toBe('false')
  panel.unmount()
})

it('binds only an explicitly selected local USB probe from the lobby before any identity or target requests', async () => {
  const selected = { probe_id: 'usb-2', alias: 'Bench', port: 'SIM2', local_usb: true }
  const lobby = { probe_id: 'lobby', connected: false, busy: false, status: 'unselected', device_generation: 4, probe: null,
    probes: [{ ...selected, probe_id: 'wifi-1', local_usb: false }, selected], clients: [], streams: [], project_root: '.' }
  let state: object = lobby
  bindProbe.mockImplementationOnce(async (id: string) => {
    state = { ...lobby, probe_id: id, status: 'present', device_generation: 5, probe: selected }
    return { probe_id: id, device_generation: 5 }
  })
  const fetch = vi.fn(async () => ({ ok: true, json: async () => state }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = mount(RuntimePanel)
  try {
    await flushPromises()
    expect(wrapper.get('[data-testid=runtime-environment]').attributes('open')).toBeUndefined()
    expect(wrapper.get('[data-testid=runtime-sessions]').attributes('open')).toBeUndefined()
    expect(wrapper.get('[data-testid=runtime-diagnostics]').attributes('open')).toBeUndefined()
    expect(wrapper.text()).not.toContain('原设备未就绪')
    const choose = wrapper.get('[data-testid=lobby-probe]')
    expect(choose.findAll('option')).toHaveLength(2)
    const bind = wrapper.get('[data-testid=bind-probe]')
    expect(bind.attributes('disabled')).toBeDefined()
    await choose.setValue('usb-2')
    expect(bindProbe).not.toHaveBeenCalled()
    await bind.trigger('click')
    await flushPromises()
    expect(bindProbe).toHaveBeenCalledWith('usb-2')
    expect(wrapper.get('[data-testid=settings-identity]').attributes('disabled')).toBeUndefined()
    expect(fetch.mock.calls.map(call => call[0])).toEqual(['/api/runtime/control/status','/api/runtime/control/status'])
  } finally {
    wrapper.unmount()
    bindProbe.mockReset()
  }
})
