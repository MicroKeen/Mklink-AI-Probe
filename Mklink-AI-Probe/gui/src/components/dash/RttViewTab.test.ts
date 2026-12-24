import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref, shallowRef } from 'vue'
import { nextTick } from 'vue'
import { saveDesktopSettings, type DesktopSettings } from '../../lib/desktopSettings'
import { StreamType } from '../../lib/stream/protocol'
import { StreamDecoder } from '../../workers/streamDecoder.worker'
import RttViewTab from './RttViewTab.vue'

class MemoryStorage implements Storage {
  private readonly values = new Map<string, string>()
  get length(): number { return this.values.size }
  clear(): void { this.values.clear() }
  getItem(key: string): string | null { return this.values.get(key) ?? null }
  key(index: number): string | null { return [...this.values.keys()][index] ?? null }
  removeItem(key: string): void { this.values.delete(key) }
  setItem(key: string, value: string): void { this.values.set(key, value) }
}

const mocks = vi.hoisted(() => ({
  useBinaryStream: vi.fn(),
  binary: {
    rttLines: null as any,
    rttTerminal: null as any,
    waveformBatch: null as any,
    envelope: null as any,
    telemetry: null as any,
    state: null as any,
    error: null as any,
    start: vi.fn(), stop: vi.fn(), reset: vi.fn(), configure: vi.fn(),
    requestVisibleRange: vi.fn(),
  },
  terminalBinary: {
    rttLines: null as any,
    rttTerminal: null as any,
    waveformBatch: null as any,
    envelope: null as any,
    telemetry: null as any,
    state: null as any,
    error: null as any,
    start: vi.fn(), stop: vi.fn(), reset: vi.fn(), configure: vi.fn(),
    requestVisibleRange: vi.fn(),
  },
  saveBlobFile: vi.fn(),
  dash: {
    state: null as any, error: null as any,
    start: vi.fn(), stop: vi.fn(), pause: vi.fn(), resume: vi.fn(),
  },
  checkConflict: vi.fn(),
  api: {
    deviceStatus: { value: { axf: { loaded: false, axf_path: '', display_name: '' } } },
    findRtt: vi.fn(),
    writeRtt: vi.fn(),
    setRttEncoding: vi.fn(),
  },
  status: { running: false, numeric_channels: [], down_buffers: [] } as Record<string, unknown>,
  scheduler: {
    render: null as null | (() => void),
    start: vi.fn(), stop: vi.fn(), invalidate: vi.fn(),
    recordCollection: vi.fn(), dispose: vi.fn(),
  },
}))

vi.mock('../../composables/useBinaryStream', () => ({ useBinaryStream: mocks.useBinaryStream }))
vi.mock('../../lib/downloadTextFile', () => ({
  saveBlobFile: mocks.saveBlobFile,
  timestampedLogName: (prefix: string) => `${prefix}-test.log`,
}))
vi.mock('../../composables/useDashboard', () => ({ useDashboard: () => mocks.dash }))
vi.mock('../../composables/useEventSource', () => ({
  useEventSource: () => { throw new Error('RTT high-rate SSE must not be constructed') },
}))
vi.mock('../../composables/useResourceStatus', () => ({
  useResourceStatus: () => ({ checkConflict: mocks.checkConflict }),
}))
vi.mock('../../composables/useMklinkApi', () => ({ useMklinkApi: () => mocks.api }))
vi.mock('../../lib/stream/renderScheduler', () => ({
  RenderScheduler: class {
    constructor(render: () => void) { mocks.scheduler.render = render }
    start = mocks.scheduler.start
    stop = mocks.scheduler.stop
    invalidate = mocks.scheduler.invalidate
    recordCollection = mocks.scheduler.recordCollection
    dispose = mocks.scheduler.dispose
  },
}))

describe('RttViewTab binary migration', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllEnvs()
  })

  beforeEach(() => {
    vi.clearAllMocks()
    mocks.api.deviceStatus.value.axf = { loaded: false, axf_path: '', display_name: '' }
    mocks.binary.rttLines = shallowRef(null)
    mocks.binary.rttTerminal = shallowRef(null)
    mocks.binary.waveformBatch = shallowRef(null)
    mocks.binary.envelope = shallowRef(null)
    mocks.binary.telemetry = shallowRef(null)
    mocks.binary.state = shallowRef({ phase: 'stopped' })
    mocks.binary.error = shallowRef(null)
    mocks.terminalBinary.rttLines = shallowRef(null)
    mocks.terminalBinary.rttTerminal = shallowRef(null)
    mocks.terminalBinary.waveformBatch = shallowRef(null)
    mocks.terminalBinary.envelope = shallowRef(null)
    mocks.terminalBinary.telemetry = shallowRef(null)
    mocks.terminalBinary.state = shallowRef({ phase: 'stopped' })
    mocks.terminalBinary.error = shallowRef(null)
    mocks.dash.state = ref('idle')
    mocks.dash.error = ref(null)
    mocks.useBinaryStream.mockImplementation(name => (
      name.startsWith('rtt-terminal-') ? mocks.terminalBinary : mocks.binary
    ))
    mocks.saveBlobFile.mockReset().mockResolvedValue(true)
    mocks.checkConflict.mockResolvedValue([])
    mocks.scheduler.render = null
    mocks.dash.start.mockResolvedValue(true)
    mocks.dash.stop.mockResolvedValue(true)
    mocks.api.findRtt.mockResolvedValue({ found: true, addr: '0x20001A40' })
    mocks.api.writeRtt.mockImplementation(async data => ({ sent_bytes: data.length }))
    mocks.api.setRttEncoding.mockImplementation(async encoding => ({ encoding }))
    mocks.status = { running: false, numeric_channels: [], down_buffers: [] }
    vi.stubGlobal('localStorage', new MemoryStorage())
    localStorage.clear()
    saveDesktopSettings(localStorage, desktopSettings({ rttAddress: '0x20000000' }))
    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => ({
      ok: true,
      json: async () => mocks.status,
    })))
  })

  function desktopSettings(overrides: Partial<DesktopSettings> = {}): DesktopSettings {
    return {
      version: 1,
      symbolPath: '',
      symbolDisplayPath: '',
      rttAddress: '',
      rttEncoding: 'utf-8',
      transmitMode: 'text',
      lineEnding: '',
      sendHistory: [],
      ...overrides,
    }
  }

  it('exposes each actual RTT channel to the Agent and restores only this panel display', async () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: false, panelId: 'rtt_full' } })
    await flushPromises()
    expect(wrapper.vm.catalog().some(action => action.name === 'channel.0.rtt.view.set')).toBe(true)
    await wrapper.vm.execute('channel.0.rtt.view.set', { mode: 'hex', chart: true })
    expect(wrapper.vm.read().channels[0].view.mode).toBe('hex')
    wrapper.vm.restore({ hidden: [0], channels: { 0: { mode: 'log', chart: false } } })
    expect(wrapper.vm.read().channels[0].view.mode).toBe('log')
    expect(wrapper.vm.read().view.hidden).toEqual([0])
    expect(mocks.dash.start).not.toHaveBeenCalled()
    expect(mocks.api.writeRtt).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each([
    { idcode: '0x1ba01477' },
    { idcode: null, target_attach: { profile: 'S32K314', mem_ap: 4 } },
  ])('reads channels on the confirmed target and retains the preview across idle polling: %j', async identity => {
    vi.useFakeTimers()
    vi.mocked(fetch).mockImplementation(async (url) => ({ ok: true, json: async () =>
      String(url).endsWith('/api/device/status') ? { connected: true, probe_id: 'usb-b', device_generation: 7, ...identity } :
      String(url).endsWith('/rtt-control-block') ? { channels: [0, 2], up_buffers: [{ channel: 0 }, { channel: 2 }] } : mocks.status,
    }) as Response)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    await wrapper.get('[data-testid=rtt-search]').trigger('click')
    await flushPromises()
    expect(fetch).toHaveBeenCalledWith('/api/device/rtt-control-block', expect.objectContaining({
      body: JSON.stringify({ address: '0x20001A40' }),
      headers: expect.objectContaining({ 'X-MKLink-Probe': 'usb-b', 'X-MKLink-Device-Generation': '7' }),
    }))
    expect(wrapper.get('[data-testid=rtt-channel-2]').element).toHaveProperty('checked', true)
    expect(wrapper.text()).toContain('CH 2')
    expect(mocks.dash.start).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.find('[data-testid=rtt-channel-2]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('does not read control blocks without a recognized chip', async () => {
    vi.mocked(fetch).mockImplementation(async (url) => ({ ok: true, json: async () =>
      String(url).endsWith('/api/device/status') ? { connected: true, idcode: '0x0' } : mocks.status,
    }) as Response)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid=rtt-search]').trigger('click'); await flushPromises()
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).endsWith('/rtt-control-block'))).toBe(false)
    expect(wrapper.get('[data-testid=rtt-address]').element).toHaveProperty('value', '0x20001A40')
    wrapper.unmount()
  })

  it('ignores a control-block response after the address is edited', async () => {
    let resolve!: (value: unknown) => void
    vi.mocked(fetch).mockImplementation(async (url) => ({ ok: true, json: async () =>
      String(url).endsWith('/api/device/status') ? { connected: true, idcode: '0x1ba01477' } :
      String(url).endsWith('/rtt-control-block') ? new Promise(r => { resolve = r }) : mocks.status,
    }) as Response)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid=rtt-search]').trigger('click'); await flushPromises()
    await wrapper.get('[data-testid=rtt-address]').setValue('0x20000200')
    resolve({ channels: [0, 7], up_buffers: [] }); await flushPromises()
    expect(wrapper.find('[data-testid=rtt-channel-7]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('subscribes only while the RTT panel is visible', async () => {
    mocks.status = { running: true, channels: [0], down_buffers: [] }
    const wrapper = mount(RttViewTab, { props: { active: false, deviceConnected: true } })
    await flushPromises()
    const panel = wrapper.getComponent({ name: 'RttChannelPanel' })
    expect(panel.props('running')).toBe(false)
    await wrapper.setProps({ active: true })
    expect(panel.props('running')).toBe(true)
    await wrapper.setProps({ active: false })
    expect(panel.props('running')).toBe(false)
    wrapper.unmount()
  })

  it('fits manually resized panels on blank double-click without resetting on controls', async () => {
    mocks.status = { running: false, channels: [0, 1] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const panels = wrapper.findAll('.rtt-channel-panel')
    for (const panel of panels) (panel.element as HTMLElement).style.cssText = 'width: 410px; height: 470px'
    await wrapper.get('[data-testid=channel-pause]').trigger('dblclick')
    expect((panels[0]!.element as HTMLElement).style.width).toBe('410px')
    await wrapper.get('.rtt-channel-grid').trigger('dblclick')
    expect(wrapper.get('.rtt-channel-grid').classes()).toContain('auto-fit')
    for (const panel of panels) expect((panel.element as HTMLElement).style.cssText).toBe('')
    expect(mocks.dash.stop).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('retains independent logs while another channel is paused or switched to terminal', async () => {
    vi.useFakeTimers()
    const streams = new Map<string, typeof mocks.binary>()
    mocks.useBinaryStream.mockImplementation((name: string) => {
      const state = { ...mocks.binary, rttLines: shallowRef(null), rttTerminal: shallowRef(null), waveformBatch: shallowRef(null), envelope: shallowRef(null) }
      streams.set(name, state)
      return state
    })
    mocks.status = { running: true, channels: [0, 1], down_buffers: [] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const panels = wrapper.findAllComponents({ name: 'RttChannelPanel' })
    await panels[0]!.get('[data-testid=channel-pause]').trigger('click')
    for (const ch of [0, 1]) streams.get(`rtt-${ch}`)!.rttLines.value = { type: 'rtt-lines', sequence: 1n, lines: [{ timestampNs: 1n, level: 'raw', text: `channel-${ch}` }] }
    await nextTick(); await vi.advanceTimersByTimeAsync(100)
    const logs = panels.map(p => p.findComponent({ name: 'VirtualLogPanel' }).vm as any)
    expect(logs[0].retainedCount).toBe(0)
    expect(logs[1].retainedCount).toBe(1)
    await panels[0]!.get('[data-testid=channel-pause]').trigger('click')
    await vi.advanceTimersByTimeAsync(100)
    expect(logs[0].exportText()).toContain('channel-0')
    expect(logs[0].exportText()).not.toContain('channel-1')
    await panels[1]!.get('[data-testid=rtt-log-mode]').trigger('click')
    await panels[1]!.get('[data-testid=rtt-terminal-mode]').trigger('click')
    await panels[1]!.get('[data-testid=rtt-log-mode]').trigger('click')
    expect(logs[1].exportText()).toContain('channel-1')
    expect(logs[1].exportText()).not.toContain('channel-0')
    wrapper.unmount()
  })

  it('renders each channel once with a fixed send destination', async () => {
    mocks.status = { running: true, channels: [2, 5], down_buffers: [{ channel: 2, active: true }, { channel: 5, active: true }] }
    mocks.api.writeRtt.mockImplementation(async data => ({ sent_bytes: data.length }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    expect(wrapper.findAll('[data-channel="2"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-channel="5"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="rtt-view-channel"]').exists()).toBe(false)
    const panel = wrapper.findAllComponents({ name: 'RttChannelPanel' })[1]!
    const payload = new Uint8Array([10])
    await panel.findComponent({ name: 'RttTransmitBar' }).props('send')(payload)
    expect(mocks.api.writeRtt).toHaveBeenCalledWith(payload, 5)
    await vi.waitFor(() => expect(panel.get('.virtual-log-level').text()).toBe('TX'))
    expect(panel.get('.virtual-log-time').text()).toMatch(/^\d{2}:\d{2}:\d{2}\.\d{3}$/)
    wrapper.unmount()
  })

  it('uses discovered channel checkboxes to hide panels without stopping capture or discarding history', async () => {
    mocks.status = { running: true, channels: [1, 3], up_buffers: [
      { channel: 1, active: true, name: 'Console' }, { channel: 3, active: true, name: 'Telemetry' },
    ] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    expect(wrapper.findAll('.rtt-channel-options input')).toHaveLength(2)
    expect(wrapper.find('#rtt-channels').exists()).toBe(false)
    const panel = wrapper.findAllComponents({ name: 'RttChannelPanel' })[1]!
    const element = panel.element
    await wrapper.get('[data-testid="rtt-channel-3"]').setValue(false)
    expect(panel.attributes('style')).toContain('display: none')
    expect(mocks.dash.stop).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="rtt-channel-3"]').setValue(true)
    expect(wrapper.findAllComponents({ name: 'RttChannelPanel' })[1]!.element).toBe(element)
    expect(panel.attributes('style') || '').not.toContain('display: none')
    await wrapper.get('[data-testid="rtt-channel-3"]').setValue(false)
    wrapper.unmount()
    const reopened = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    expect(reopened.get('[data-testid="rtt-channel-3"]').element).toHaveProperty('checked', false)
    expect(reopened.get('[data-channel="3"]').attributes('style')).toContain('display: none')
    reopened.unmount()
  })

  it('records only bytes accepted by RTT and leaves failed sends out of traffic', async () => {
    mocks.status = { running: true, channels: [0], down_buffers: [{ channel: 0, active: true }] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const panel = wrapper.findComponent({ name: 'RttChannelPanel' })
    const send = panel.findComponent({ name: 'RttTransmitBar' }).props('send')
    mocks.api.writeRtt.mockResolvedValueOnce({ sent_bytes: 2 })
    await expect(send(new TextEncoder().encode('ABCD'))).rejects.toThrow()
    await vi.waitFor(() => expect(panel.text()).toContain('AB'))
    expect(panel.text()).not.toContain('ABCD')
    mocks.api.writeRtt.mockRejectedValueOnce(new Error('offline'))
    await expect(send(new TextEncoder().encode('failed-message'))).rejects.toThrow('offline')
    expect(panel.text()).not.toContain('failed-message')
    wrapper.unmount()
  })

  it('keeps both output histories mounted and shows the terminal by default', () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    expect(mocks.useBinaryStream).toHaveBeenCalledWith('rtt-0', expect.any(Object))
    expect(mocks.useBinaryStream).toHaveBeenCalledWith('rtt-terminal-0', expect.any(Object))
    expect(wrapper.findComponent({ name: 'VirtualLogPanel' }).exists()).toBe(true)
    expect(wrapper.findComponent({ name: 'RttTerminalPanel' }).exists()).toBe(true)
    expect(wrapper.find('[data-testid="rtt-save-log"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('keeps acquisition attached while a symbol reload waits and adopts the address only after applying', async () => {
    vi.useFakeTimers()
    mocks.status = { running: true, down_buffers: [], numeric_channels: [] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const stopped = mocks.terminalBinary.stop.mock.calls.length
    mocks.status.file_source_change = { sequence: 1, pending: true, state: 'awaiting-reload', rtt_addr: '0x20000040' }
    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    expect(wrapper.get('[data-testid="rtt-address"]').element).toHaveProperty('value', '0x20000000')
    expect(wrapper.find('[data-testid="rtt-source-notice"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid=channel-pause]').text()).toContain('暂停')
    expect(mocks.terminalBinary.stop.mock.calls.length).toBe(stopped)
    expect(wrapper.get('[data-testid="reload-sources"]').text()).toBe('核对 RTT 地址')
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).endsWith('/reload-sources'))).toBe(false)
    await wrapper.get('[data-testid="reload-sources"]').trigger('click')
    await flushPromises()
    expect(fetch).toHaveBeenCalledWith('/api/symbols/reload-sources?scope=rtt', { method: 'POST' })
    mocks.status.running = false
    mocks.status.file_source_change = { sequence: 2, pending: false, state: 'applied', rtt_addr: '0x20000040', message: '请确认目标固件后重新启动' }
    await vi.advanceTimersByTimeAsync(1000)
    await flushPromises()
    expect(wrapper.get('[data-testid="rtt-address"]').element).toHaveProperty('value', '0x20000040')
    expect(wrapper.find('[data-testid="rtt-source-notice"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="reload-sources"]').exists()).toBe(false)
    expect(wrapper.get('.control-toolbar').text()).toContain('开始')
    expect(wrapper.get('.control-toolbar').text()).not.toContain('重试')
    // A new viewer may see an earlier applied event while another client is running RTT.
    wrapper.unmount()
    mocks.status.running = true
    const viewer = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    expect(viewer.get('[data-testid=channel-pause]').text()).toContain('暂停')
    viewer.unmount()
  })

  it('keeps RTT setup available while disconnected but requires an explicit connection', async () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: false } })

    expect(wrapper.get('.setup-device').text()).toContain('连接 MKLink 设备')
    expect(wrapper.get('[data-testid="rtt-address"]').exists()).toBe(true)
    expect(wrapper.get('.control-toolbar .btn-primary').attributes('disabled')).toBeDefined()

    await wrapper.get('[data-testid=channel-pause]').trigger('click')
    await flushPromises()

    expect(mocks.dash.start).not.toHaveBeenCalled()
    expect(wrapper.findComponent({ name: 'RttTerminalPanel' }).props('inputEnabled')).toBe(false)
    wrapper.unmount()
  })

  it('switches between log and terminal views without restarting RTT', async () => {
    mocks.status = { running: true, numeric_channels: [], down_buffers: [] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()

    expect(wrapper.get('[data-testid="rtt-terminal-mode"]').attributes('aria-pressed')).toBe('true')
    expect(wrapper.findComponent({ name: 'VirtualLogPanel' }).exists()).toBe(true)
    expect(wrapper.findComponent({ name: 'RttTerminalPanel' }).exists()).toBe(true)
    expect(mocks.terminalBinary.start).toHaveBeenCalled()
    expect(mocks.binary.start).not.toHaveBeenCalled()

    mocks.terminalBinary.rttTerminal.value = {
      type: 'rtt-terminal', sequence: 1n, text: '\x1b[31merror\x1b[0m\r',
    }
    await nextTick()

    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    expect(wrapper.get('[data-testid="rtt-log-mode"]').attributes('aria-pressed')).toBe('true')
    expect(wrapper.findComponent({ name: 'RttTerminalPanel' }).exists()).toBe(true)
    expect(wrapper.findComponent({ name: 'VirtualLogPanel' }).exists()).toBe(true)
    expect(wrapper.find('[data-testid="rtt-chart-toggle"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="traffic-open"]').exists()).toBe(true)
    expect(mocks.terminalBinary.stop).toHaveBeenCalled()
    expect(mocks.binary.start).toHaveBeenCalled()
    expect(mocks.dash.start).not.toHaveBeenCalled()
    expect(mocks.dash.stop).not.toHaveBeenCalled()

    mocks.binary.start.mockClear()
    await wrapper.get('[data-testid="rtt-terminal-mode"]').trigger('click')
    expect(mocks.binary.stop).toHaveBeenCalled()
    expect(mocks.binary.start).not.toHaveBeenCalled()
    expect(mocks.terminalBinary.start).toHaveBeenCalledTimes(2)
    await wrapper.get('[data-testid="rtt-hex-mode"]').trigger('click')
    expect(mocks.binary.start).not.toHaveBeenCalled()
    expect(mocks.terminalBinary.stop).toHaveBeenCalled()
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')

    await wrapper.get('[data-testid="rtt-clear-logs"]').trigger('click')
    expect(wrapper.get('[data-testid="rtt-clear-logs"]').attributes('aria-label')).toBe('清除日志')
    wrapper.unmount()
  })

  it('batches terminal keyboard input through the existing RTT Down Buffer API', async () => {
    vi.useFakeTimers()
    mocks.status = {
      running: true,
      numeric_channels: [],
      down_buffers: [{ channel: 0, active: true }],
    }
    mocks.dash.state.value = 'running'
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const terminal = wrapper.findComponent({ name: 'RttTerminalPanel' })
    expect(terminal.props('inputEnabled')).toBe(true)

    terminal.vm.$emit('input', 'he')
    terminal.vm.$emit('input', 'lp\r')
    await vi.advanceTimersByTimeAsync(8)
    await flushPromises()

    expect(mocks.api.writeRtt).toHaveBeenCalledTimes(1)
    expect(Array.from(mocks.api.writeRtt.mock.calls[0][0])).toEqual(
      Array.from(new TextEncoder().encode('help\r')),
    )
    wrapper.unmount()
  })

  it('keeps the s and Enter queued while the preceding terminal l is still being sent', async () => {
    vi.useFakeTimers()
    mocks.status = { running: true, numeric_channels: [], down_buffers: [{ channel: 0, active: true }] }
    mocks.dash.state.value = 'running'
    let finishFirst!: (value: { sent_bytes: number }) => void
    mocks.api.writeRtt.mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const terminal = wrapper.findComponent({ name: 'RttTerminalPanel' })
    terminal.vm.$emit('input', 'l')
    await vi.advanceTimersByTimeAsync(8)
    terminal.vm.$emit('input', 's')
    await vi.advanceTimersByTimeAsync(8)
    terminal.vm.$emit('input', '\r')
    await vi.advanceTimersByTimeAsync(8)
    expect(mocks.api.writeRtt).toHaveBeenCalledTimes(1)
    finishFirst({ sent_bytes: 1 })
    await flushPromises()
    expect(mocks.api.writeRtt.mock.calls.map(call => Array.from(call[0]))).toEqual([[0x6c], [0x73], [0x0d]])
    wrapper.unmount()
  })

  it('keeps shared capture controls outside per-channel display controls', async () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')

    expect(wrapper.find('.rtt-config-row').exists()).toBe(true)
    expect(wrapper.find('.rtt-config-row > .control-toolbar').exists()).toBe(true)
    expect(wrapper.find('.rtt-primary-tools .encoding-control').exists()).toBe(true)
    expect(wrapper.find('.rtt-primary-tools .stream-metrics').exists()).toBe(true)
    expect(wrapper.find('.rtt-secondary-tools [data-testid="rtt-chart-toggle"]').exists()).toBe(true)
    expect(wrapper.find('.rtt-secondary-tools [data-testid="rtt-clear-logs"]').exists()).toBe(true)
    expect(wrapper.find('.rtt-format-note').exists()).toBe(false)
    expect(wrapper.find('.format-help-popover').exists()).toBe(false)

    vi.spyOn(wrapper.get('[data-testid="rtt-format-help"]').element, 'getBoundingClientRect').mockReturnValue({ x: 100, y: 100, left: 100, right: 126, top: 100, bottom: 126, width: 26, height: 26 } as DOMRect)
    await wrapper.get('[data-testid="rtt-format-help"]').trigger('click')
    expect(wrapper.get('.format-help-popover').text()).toContain('temp=25.3,speed=1200')
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    await nextTick()
    expect(wrapper.find('.format-help-popover').exists()).toBe(false)
    expect(wrapper.get('[data-testid="rtt-format-help"]').attributes('aria-expanded')).toBe('false')
    wrapper.unmount()
  })

  it('polls RTT status through the browser page origin', async () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()

    expect(fetch).toHaveBeenCalledWith(
      '/api/dash/rtt/status',
    )
    wrapper.unmount()
  })

  it('keeps the text data panel visible before RTT text arrives and after clear', async () => {
    vi.useFakeTimers()
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')

    expect(wrapper.get('.rtt-view-log').classes()).not.toContain('is-empty')

    mocks.binary.rttLines.value = {
      type: 'rtt-lines', sequence: 1n,
      lines: [{ timestampNs: 1n, level: 'raw', text: 'first-line' }],
    }
    await nextTick()
    vi.advanceTimersByTime(100)
    await nextTick()

    expect(wrapper.get('.rtt-view-log').classes()).not.toContain('is-empty')
    await wrapper.get('.btn-clear').trigger('click')
    expect(wrapper.get('.rtt-view-log').classes()).not.toContain('is-empty')
    wrapper.unmount()
  })

  it.each([0,1,2,3,4,5,6,7])('isolates replay from live traffic and sends on RTT %i', async(channel) => {
    vi.useFakeTimers()
    const streams = new Map<string, typeof mocks.binary>()
    mocks.useBinaryStream.mockImplementation((name: string) => {
      const state = { ...mocks.binary, rttLines: shallowRef(null), rttTerminal: shallowRef(null), waveformBatch: shallowRef(null), envelope: shallowRef(null) }
      streams.set(name, state); return state
    })
    mocks.status = { running: true, channels: [0,1,2,3,4,5,6,7], down_buffers: [{channel,active:true}] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    try {
      await flushPromises()
      const panel = wrapper.findAllComponents({name:'RttChannelPanel'})[channel]!
      await panel.get('[data-testid=rtt-log-mode]').trigger('click')
      const controls = panel.findComponent({name:'TrafficLogControls'})
      expect(controls.props('channel')).toBe(channel)
      controls.vm.$emit('state',true); controls.vm.$emit('reset')
      controls.vm.$emit('batch',[{source:String(channel),session:'recorded',direction:'TX',time:1,hex:'0061ff',lost_bytes:0}])
      streams.get(`rtt-${channel}`)!.rttLines.value = {type:'rtt-lines',sequence:1n,lines:[{timestampNs:1n,level:'raw',text:'live-must-not-mix'}]}
      await nextTick(); await vi.advanceTimersByTimeAsync(100)
      const log = panel.findComponent({name:'VirtualLogPanel'})
      expect(Array.from((log.vm as any).exportRaw())).toEqual([0,97,255])
      expect(panel.get(`[data-testid=rtt-channel-${channel}-send]`).attributes('disabled')).toBeDefined()
      expect(mocks.api.writeRtt).not.toHaveBeenCalled()
      expect(mocks.dash.stop).not.toHaveBeenCalled()
      controls.vm.$emit('reset'); controls.vm.$emit('state',false)
      await nextTick()
      expect(Array.from((log.vm as any).exportRaw())).toEqual([])
      expect(panel.findComponent({name:'RttTransmitBar'}).props('enabled')).toBe(true)
    } finally {wrapper.unmount()}
  })

  it('starts and stops the binary lifecycle with dashboard controls', async () => {
    mocks.status = {
      running: true,
      control_block_addr: '0x20000000',
      numeric_channels: [],
      down_buffers: [{ channel: 0, active: true }],
    }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('.btn-primary').trigger('click')
    await flushPromises()
    expect(wrapper.findAllComponents({ name: 'RttChannelPanel' })).toHaveLength(1)
    expect(mocks.dash.start).toHaveBeenCalledWith({
      addr: '0x20000000', mode: 0, search_size: 0, encoding: 'utf-8', all_channels: true,
    })
    expect(mocks.terminalBinary.start).toHaveBeenCalled()
    mocks.dash.state.value = 'running'
    await nextTick()
    await wrapper.get('.btn-danger').trigger('click')
    expect(mocks.terminalBinary.stop).toHaveBeenCalled()
    wrapper.unmount()
  })

  it.each([false, true])('keeps the viewer and render pause=%s when shared stop is refused', async (paused) => {
    mocks.status = { running: true, numeric_channels: [], down_buffers: [{ channel: 0, active: true }] }
    mocks.dash.state.value = 'running'
    let finishStop!: (value: boolean) => void
    mocks.dash.stop.mockReturnValueOnce(new Promise(resolve => { finishStop = resolve }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const toolbar = wrapper.findComponent({ name: 'ControlToolbar' })
    if (paused) await wrapper.get('[data-testid=channel-pause]').trigger('click')
    await nextTick()
    const before = mocks.terminalBinary.stop.mock.calls.length
    toolbar.vm.$emit('stop')
    toolbar.vm.$emit('stop')
    await nextTick()
    expect(mocks.dash.stop).toHaveBeenCalledOnce()
    expect(mocks.terminalBinary.stop).toHaveBeenCalledTimes(before)
    mocks.dash.error.value = 'Other clients subscribe to this acquisition'
    finishStop(false)
    await flushPromises()
    expect(toolbar.props('state')).toBe('running')
    expect(wrapper.get('[data-testid=channel-pause]').text()).toContain(paused ? '继续' : '暂停')
    expect(wrapper.get('.rtt-error').text()).toContain('其他窗口或应用也在使用本次采集')
    expect(toolbar.text()).not.toContain('重试')
    expect(mocks.terminalBinary.stop).toHaveBeenCalledTimes(before)
    mocks.dash.stop.mockResolvedValueOnce(true)
    toolbar.vm.$emit('stop')
    await flushPromises()
    expect(toolbar.props('state')).toBe('idle')
    expect(mocks.terminalBinary.stop).toHaveBeenCalledTimes(before + 1)
    wrapper.unmount()
  })

  it('changes only the addressed channel encoding without rewriting other panel settings', async () => {
    mocks.status = { running: true, channels: [0, 1], down_buffers: [] }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    await wrapper.get('[data-channel="1"] [data-testid="rtt-encoding"]').setValue('gbk')
    await flushPromises()
    expect(fetch).toHaveBeenCalledWith('/api/dash/rtt/encoding', expect.objectContaining({body: JSON.stringify({channel: 1, encoding: 'gbk'})}))
    expect((wrapper.get('[data-channel="0"] [data-testid="rtt-encoding"]').element as HTMLSelectElement).value).toBe('utf-8')
    expect(mocks.dash.start).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('switches from a conflicting SuperWatch session without confirmation', async () => {
    mocks.checkConflict.mockResolvedValue(['superwatch'])
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    mocks.status = {
      running: true,
      control_block_addr: '0x20000000',
      numeric_channels: [],
      down_buffers: [],
    }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('.btn-primary').trigger('click')
    await flushPromises()

    expect(confirm).not.toHaveBeenCalled()
    expect(mocks.dash.start).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('shows startup feedback and deduplicates repeated RTT start clicks', async () => {
    let resolveStart!: (value: boolean) => void
    mocks.dash.start.mockReturnValueOnce(new Promise(resolve => { resolveStart = resolve }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    const toolbar = wrapper.findComponent({ name: 'ControlToolbar' })

    toolbar.vm.$emit('start')
    toolbar.vm.$emit('start')
    await nextTick()

    expect(mocks.dash.start).toHaveBeenCalledOnce()
    expect(toolbar.text()).toContain('启动中')

    resolveStart(false)
    await flushPromises()
    wrapper.unmount()
  })

  it('accepts a backend ready after 18 seconds without cancelling preparation', async () => {
    vi.useFakeTimers()
    mocks.dash.start.mockImplementationOnce(async () => {
      mocks.status = { running: true, control_block_addr: null, down_buffers: [] }
      return true
    })
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    const toolbar = wrapper.findComponent({ name: 'ControlToolbar' })
    toolbar.vm.$emit('start')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(18_000)
    expect(mocks.dash.stop).not.toHaveBeenCalled()
    expect(toolbar.text()).toContain('启动中')
    mocks.status = { running: true, control_block_addr: '0x20000108', down_buffers: [] }
    await vi.advanceTimersByTimeAsync(500)
    await flushPromises()
    expect(mocks.terminalBinary.start).toHaveBeenCalled()
    expect(toolbar.props('state')).not.toBe('error')
    wrapper.unmount()
  })

  it('stops a timed-out RTT start and ignores a late running status', async () => {
    vi.useFakeTimers()
    mocks.dash.stop
      .mockResolvedValueOnce(false)
      .mockResolvedValueOnce(true)
    mocks.dash.start.mockImplementationOnce(async () => {
      mocks.status = {
        running: true,
        control_block_addr: null,
        numeric_channels: [],
        down_buffers: [],
      }
      return true
    })
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    const toolbar = wrapper.findComponent({ name: 'ControlToolbar' })

    toolbar.vm.$emit('start')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(61_000)
    await flushPromises()

    expect(mocks.dash.stop).toHaveBeenCalledTimes(2)
    expect(mocks.binary.stop).toHaveBeenCalled()
    const startCalls = mocks.binary.start.mock.calls.length

    await vi.advanceTimersByTimeAsync(1_000)
    await flushPromises()
    expect(mocks.binary.start).toHaveBeenCalledTimes(startCalls)
    expect(toolbar.props('state')).toBe('error')
    wrapper.unmount()
  })

  it('searches the selected AXF/ELF and fills the editable RTT address', async () => {
    saveDesktopSettings(localStorage, desktopSettings({
      symbolPath: 'C:\\firmware\\app.elf',
      rttAddress: '0x20000000',
    }))
    mocks.api.findRtt.mockResolvedValueOnce({
      found: true, addr: '0x20001A40', source: 'binary:app.elf',
    })
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    await flushPromises()

    expect(mocks.api.findRtt).toHaveBeenCalledWith('C:\\firmware\\app.elf')
    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('0x20001A40')
    expect(JSON.parse(localStorage.getItem('mklink.desktop.settings.v1') ?? '{}').rttAddress)
      .toBe('0x20001A40')
    expect(wrapper.get('[data-testid="rtt-search"]').attributes('title')).toBe('binary:app.elf')
    wrapper.unmount()
  })

  it('labels and searches the active file selected by another window while a local path is pending', async () => {
    saveDesktopSettings(localStorage, desktopSettings({ symbolPath: 'C:\\draft\\pending.axf' }))
    const path = '/project/.mklink/uploads/file-sources/abc.elf'
    mocks.api.deviceStatus.value.axf = { loaded: true, axf_path: path, display_name: 'motor.elf' }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: false } })
    const button = wrapper.get('[data-testid="rtt-open-symbol"]')
    expect(button.text()).toBe('motor.elf')
    expect(button.attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    expect(mocks.api.findRtt).toHaveBeenCalledWith(path)
    wrapper.unmount()
  })

  it('updates its address when RTOS Trace saves a new shared value', async () => {
    saveDesktopSettings(localStorage, desktopSettings({ rttAddress: '0x20000000' }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    saveDesktopSettings(localStorage, desktopSettings({ rttAddress: '0x0008E488' }))
    await nextTick()

    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('0x0008E488')
    wrapper.unmount()
  })

  it('falls back to project auto-detection when no AXF/ELF is selected', async () => {
    saveDesktopSettings(localStorage, desktopSettings({
      symbolPath: '   ',
    }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    await flushPromises()
    expect(mocks.api.findRtt).toHaveBeenLastCalledWith(undefined)
    wrapper.unmount()
  })

  it('does not let an in-flight search overwrite a newer manual edit', async () => {
    let resolveSearch!: (value: unknown) => void
    mocks.api.findRtt.mockReturnValueOnce(new Promise(resolve => { resolveSearch = resolve }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    await wrapper.get('[data-testid="rtt-address"]').setValue('0x20003333')
    resolveSearch({ found: true, addr: '0x20001111', source: 'binary:old.elf' })
    await flushPromises()

    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('0x20003333')
    expect(JSON.parse(localStorage.getItem('mklink.desktop.settings.v1') ?? '{}').rttAddress)
      .toBe('0x20003333')
    expect(wrapper.text()).not.toContain('binary:old.elf')
    wrapper.unmount()
  })

  it('does not apply a search result after the selected AXF changes', async () => {
    let resolveSearch!: (value: unknown) => void
    mocks.api.findRtt.mockReturnValueOnce(new Promise(resolve => { resolveSearch = resolve }))
    saveDesktopSettings(localStorage, desktopSettings({
      symbolPath: 'C:\\firmware\\old.axf',
      rttAddress: '0x20000000',
    }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    saveDesktopSettings(localStorage, desktopSettings({
      symbolPath: 'D:\\build\\next.axf',
      rttAddress: '',
    }))
    resolveSearch({ found: true, addr: '0x20001111', source: 'binary:old.axf' })
    await flushPromises()

    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('')
    expect(JSON.parse(localStorage.getItem('mklink.desktop.settings.v1') ?? '{}')).toMatchObject({
      symbolPath: 'D:\\build\\next.axf',
      rttAddress: '',
    })
    expect(wrapper.text()).not.toContain('binary:old.axf')
    wrapper.unmount()
  })

  it('ignores a previous image reload notification after selecting another file', async () => {
    saveDesktopSettings(localStorage, desktopSettings({ symbolPath: 'D:/after.axf', rttAddress: '0x20001100' }))
    Object.assign(mocks.status, { file_source_change: { state: 'applied', sequence: 99, axf_path: 'D:/before.axf', rtt_addr: '0x20002200' } })
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('[data-testid=rtt-address]').element.value).toBe('0x20001100')
    wrapper.unmount()
  })

  it('blocks RTT start until an in-flight address search completes', async () => {
    let resolveSearch!: (value: unknown) => void
    mocks.api.findRtt.mockReturnValueOnce(new Promise(resolve => { resolveSearch = resolve }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('[data-testid="rtt-search"]').trigger('click')

    const toolbar = wrapper.findComponent({ name: 'ControlToolbar' })
    expect(toolbar.get('.btn-primary').attributes('disabled')).toBeDefined()
    toolbar.vm.$emit('start')
    await nextTick()
    expect(mocks.dash.start).not.toHaveBeenCalled()

    resolveSearch({ found: true, addr: '0x20001A40', source: 'binary:app.axf' })
    await flushPromises()
    expect(toolbar.get('.btn-primary').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('preserves the current address on search failure and ignores stale results', async () => {
    let resolveFirst!: (value: unknown) => void
    const first = new Promise(resolve => { resolveFirst = resolve })
    mocks.api.findRtt
      .mockReturnValueOnce(first)
      .mockResolvedValueOnce({ found: true, addr: '0x20002222' })
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    await flushPromises()
    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('0x20002222')

    resolveFirst({ found: true, addr: '0x20001111' })
    await flushPromises()
    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('0x20002222')

    mocks.api.findRtt.mockRejectedValueOnce(new Error('未找到 RTT'))
    await wrapper.get('[data-testid="rtt-search"]').trigger('click')
    await flushPromises()
    expect((wrapper.get('[data-testid="rtt-address"]').element as HTMLInputElement).value)
      .toBe('0x20002222')
    expect(wrapper.text()).toContain('未找到 RTT')
    wrapper.unmount()
  })

  it('rejects an invalid manual address before starting', async () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-address"]').setValue('20001A40')
    await wrapper.get('.btn-primary').trigger('click')

    expect(mocks.dash.start).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('RTT 地址')
    wrapper.unmount()
  })

  it('enables transmission only while RTT has an active DownBuffer', async () => {
    vi.useFakeTimers()
    mocks.status = {
      running: true,
      numeric_channels: [],
      down_buffers: [{ channel: 0, active: true }],
    }
    mocks.dash.state.value = 'running'
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    await nextTick()

    const bar = wrapper.findComponent({ name: 'RttTransmitBar' })
    expect(bar.props('enabled')).toBe(true)
    await bar.get('[data-testid="rtt-channel-0-input"]').setValue('OK')
    await bar.get('[data-testid="rtt-channel-0-send"]').trigger('click')
    await flushPromises()
    expect(mocks.api.writeRtt).toHaveBeenCalledWith(Uint8Array.of(0x4f, 0x4b), 0)

    mocks.status = { running: true, numeric_channels: [], down_buffers: [] }
    vi.advanceTimersByTime(1_000)
    await flushPromises()
    expect(bar.props('enabled')).toBe(false)
    wrapper.unmount()
  })

  it('requires an active DownBuffer on the selected RTT channel', async () => {
    mocks.status = {
      running: true,
      numeric_channels: [],
      down_buffers: [{ channel: 1, active: true }],
    }
    mocks.dash.state.value = 'running'
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()

    expect(wrapper.findComponent({ name: 'RttTransmitBar' }).props('enabled')).toBe(false)
    wrapper.unmount()
  })

  it('disables transmission immediately when stop begins', async () => {
    vi.useFakeTimers()
    let resolveStop!: () => void
    mocks.dash.stop.mockReturnValueOnce(new Promise<void>(resolve => { resolveStop = resolve }))
    mocks.status = {
      running: true,
      numeric_channels: [],
      down_buffers: [{ channel: 0, active: true }],
    }
    mocks.dash.state.value = 'running'
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()
    const bar = wrapper.findComponent({ name: 'RttTransmitBar' })
    expect(bar.props('enabled')).toBe(true)

    await wrapper.get('.btn-danger').trigger('click')
    expect(bar.props('enabled')).toBe(false)
    resolveStop()
    await flushPromises()
    wrapper.unmount()
  })

  it('requests the numeric envelope over the actual Worker buffer time range', async () => {
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    mocks.binary.telemetry.value = { bufferedSamples: 256 }
    mocks.binary.waveformBatch.value = {
      type: 'waveform-batch', sequence: 1n, timestampNs: 2_000_000_000n,
      itemCount: 256, channelCount: 4, layout: 'sample-major-float32',
      values: new ArrayBuffer(0), times: new ArrayBuffer(0),
      bufferStartMs: 1_500, bufferEndMs: 2_000,
    }
    await nextTick()

    mocks.scheduler.render?.()

    expect(mocks.binary.requestVisibleRange).toHaveBeenCalledWith(1, 1_500, 2_000, 564)
    wrapper.unmount()
  })

  it('shows chart controls and keeps the last curve visible after pause and stop', async () => {
    mocks.status = {
      running: true,
      numeric_channels: ['temp'],
      down_buffers: [],
    }
    const clearRect = vi.fn()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      setTransform: vi.fn(), clearRect, beginPath: vi.fn(), moveTo: vi.fn(),
      lineTo: vi.fn(), stroke: vi.fn(), fillText: vi.fn(), save: vi.fn(),
      restore: vi.fn(), rect: vi.fn(), clip: vi.fn(), translate: vi.fn(),
      rotate: vi.fn(), strokeStyle: '', fillStyle: '', font: '', textAlign: '',
      lineWidth: 1,
    } as unknown as CanvasRenderingContext2D)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    mocks.binary.waveformBatch.value = {
      type: 'waveform-batch', sequence: 1n, timestampNs: 2_000_000_000n,
      itemCount: 2, channelCount: 1, layout: 'sample-major-float32',
      values: Float32Array.of(1, 2).buffer,
      times: Float64Array.of(1_000, 2_000).buffer,
      bufferStartMs: 1_000, bufferEndMs: 2_000,
    }
    await nextTick()
    mocks.binary.envelope.value = {
      type: 'render-envelope', mode: 'min-max-v1', timestampKind: 'sample-milliseconds',
      requestId: 0, pixelWidth: 640, channelCount: 1, pointCount: 2,
      candidateSampleCount: 2, values: Float32Array.of(1, 2).buffer,
      times: Float64Array.of(1_000, 2_000).buffer,
      timeIndices: Uint32Array.of(0, 1).buffer,
      channelOffsets: Uint32Array.of(0, 2).buffer,
    }
    await nextTick()

    expect(wrapper.find('.format-help-popover').exists()).toBe(false)
    vi.spyOn(wrapper.get('[data-testid="rtt-format-help"]').element, 'getBoundingClientRect').mockReturnValue({ x: 100, y: 100, left: 100, right: 126, top: 100, bottom: 126, width: 26, height: 26 } as DOMRect)
    await wrapper.get('[data-testid="rtt-format-help"]').trigger('click')
    expect(wrapper.get('.format-help-popover').text()).toContain('数据格式')
    expect(wrapper.get('.format-help-popover').text()).toContain('temp=25.3,speed=1200')
    expect(wrapper.get('[data-testid="rtt-chart-toggle"]').text()).toContain('关闭曲线')
    expect(wrapper.get('.rtt-chart-shell').isVisible()).toBe(true)

    mocks.dash.state.value = 'running'
    await nextTick()
    await wrapper.get('[data-testid=channel-pause]').trigger('click')
    await wrapper.get('.btn-danger').trigger('click')

    expect(wrapper.get('.rtt-chart-shell').isVisible()).toBe(true)
    await wrapper.get('[data-testid="rtt-chart-toggle"]').trigger('click')
    expect(wrapper.find('.rtt-chart-shell').exists()).toBe(false)
    expect(wrapper.get('[data-testid="rtt-chart-toggle"]').text()).toContain('打开曲线')
    wrapper.unmount()
  })

  it.each([
    [0, 100, ['110', '86', '62', '38', '14', '-10']],
    [-1000, 0, ['100', '-140', '-380', '-620', '-860', '-1100']],
    [0, 1, ['1.1', '0.86', '0.62', '0.38', '0.14', '-0.1']],
  ])('keeps chart axis magnitudes for %s..%s', async (minimum, maximum, labels) => {
    const fillText = vi.fn()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      setTransform: vi.fn(), clearRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(),
      lineTo: vi.fn(), stroke: vi.fn(), fillText, save: vi.fn(),
      restore: vi.fn(), rect: vi.fn(), clip: vi.fn(), translate: vi.fn(),
      rotate: vi.fn(), strokeStyle: '', fillStyle: '', font: '', textAlign: '',
      lineWidth: 1,
    } as unknown as CanvasRenderingContext2D)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    mocks.binary.waveformBatch.value = {
      itemCount: 2, channelCount: 1, bufferStartMs: 1000, bufferEndMs: 2000,
    }
    await nextTick()
    mocks.binary.envelope.value = {
      requestId: 0, channelCount: 1,
      values: Float32Array.of(minimum as number, maximum as number).buffer,
      times: Float64Array.of(1000, 2000).buffer,
      timeIndices: Uint32Array.of(0, 1).buffer,
      channelOffsets: Uint32Array.of(0, 2).buffer,
    }
    await nextTick()
    expect(fillText.mock.calls.filter(call => call[1] === 51).map(call => call[0])).toEqual(labels)
    wrapper.unmount()
  })

  it('zooms around the pointer and pans the retained RTT chart viewport', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      setTransform: vi.fn(), clearRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(),
      lineTo: vi.fn(), stroke: vi.fn(), fillText: vi.fn(), save: vi.fn(),
      restore: vi.fn(), rect: vi.fn(), clip: vi.fn(), translate: vi.fn(),
      rotate: vi.fn(), strokeStyle: '', fillStyle: '', font: '', textAlign: '',
      lineWidth: 1,
    } as unknown as CanvasRenderingContext2D)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    mocks.binary.telemetry.value = { bufferedSamples: 256 }
    mocks.binary.waveformBatch.value = {
      type: 'waveform-batch', sequence: 1n, timestampNs: 10_000_000_000n,
      itemCount: 256, channelCount: 1, layout: 'sample-major-float32',
      values: new ArrayBuffer(0), times: new ArrayBuffer(0),
      bufferStartMs: 0, bufferEndMs: 10_000,
    }
    await nextTick()

    const canvas = wrapper.get('canvas').element as HTMLCanvasElement
    Object.defineProperty(canvas, 'clientWidth', { configurable: true, value: 640 })
    Object.defineProperty(canvas, 'clientHeight', { configurable: true, value: 220 })
    canvas.getBoundingClientRect = () => ({
      x: 0, y: 0, width: 640, height: 220, top: 0, right: 640,
      bottom: 220, left: 0, toJSON: () => ({}),
    })
    mocks.scheduler.render?.()
    const initial = mocks.binary.requestVisibleRange.mock.calls.at(-1)

    await wrapper.get('canvas').trigger('wheel', { deltaY: -1, clientX: 320, clientY: 110 })
    mocks.scheduler.render?.()
    const zoomed = mocks.binary.requestVisibleRange.mock.calls.at(-1)
    expect(zoomed[2] - zoomed[1]).toBeLessThan(initial[2] - initial[1])

    const down = new MouseEvent('mousedown')
    Object.defineProperties(down, {
      button: { value: 0 }, clientX: { value: 320 }, clientY: { value: 110 },
    })
    canvas.dispatchEvent(down)
    const move = new MouseEvent('mousemove')
    Object.defineProperties(move, {
      clientX: { value: 220 }, clientY: { value: 130 },
    })
    window.dispatchEvent(move)
    window.dispatchEvent(new MouseEvent('mouseup', { button: 0 }))
    mocks.scheduler.render?.()
    const panned = mocks.binary.requestVisibleRange.mock.calls.at(-1)
    expect(panned[1]).not.toBe(zoomed[1])
    wrapper.unmount()
  })

  it('does not start the binary transport when the dashboard start fails', async () => {
    mocks.dash.start.mockResolvedValue(false)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await wrapper.get('.btn-primary').trigger('click')
    await Promise.resolve()

    expect(mocks.binary.start).not.toHaveBeenCalled()
    expect(mocks.binary.start).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('stops the binary transport and surfaces a backend runtime error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        running: false,
        error: 'RTT device entered ERROR state',
        numeric_channels: [],
      }),
    }))
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })

    await flushPromises()
    await nextTick()

    expect(mocks.binary.stop).toHaveBeenCalled()
    const toolbar = wrapper.findComponent({ name: 'ControlToolbar' })
    expect(toolbar.props('state')).toBe('error')
    expect(wrapper.get('.rtt-error').text()).toContain('RTT device entered ERROR state')
    expect(wrapper.findComponent({ name: 'RttTransmitBar' }).props('enabled')).toBe(false)
    wrapper.unmount()
  })

  it('keeps one alert outside the toolbar after failed discovery and start, then clears it on retry', async () => {
    const message = '没有找到可用的 RTT 通道。请确认板上程序已启用 RTT，并核对控制块地址和通道号。'
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid=rtt-address]').setValue('0x20000414')
    mocks.api.findRtt.mockRejectedValueOnce(new Error(message))
    await wrapper.get('[data-testid=rtt-search]').trigger('click')
    await flushPromises()
    expect(wrapper.get('.rtt-error').text()).toContain(message)
    Object.assign(mocks.status, { running: false, error: message })
    await wrapper.get('.control-toolbar .btn-primary').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[role=alert]')).toHaveLength(1)
    expect(wrapper.get('.rtt-error').text()).toContain(message)
    expect(wrapper.get('.rtt-config-row').text()).not.toContain(message)
    expect(wrapper.get('.control-toolbar').text()).toContain('重试')
    Object.assign(mocks.status, { session: 'ok', running: true, control_block_addr: '0x20000414', error: null })
    await wrapper.get('.control-toolbar .btn-primary').trigger('click')
    await flushPromises()
    expect(wrapper.find('.rtt-error').exists()).toBe(false)
    wrapper.unmount()
  })

  it('returns to idle when another dashboard stops RTT in the backend', async () => {
    vi.useFakeTimers()
    mocks.status = {
      running: true,
      numeric_channels: ['temp'],
      down_buffers: [],
    }
    mocks.dash.state.value = 'running'
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await flushPromises()

    expect(wrapper.findComponent({ name: 'ControlToolbar' }).props('state')).toBe('running')
    mocks.status = {
      running: false,
      numeric_channels: ['temp'],
      down_buffers: [],
    }
    await vi.advanceTimersByTimeAsync(1_000)
    await flushPromises()

    expect(wrapper.findComponent({ name: 'ControlToolbar' }).props('state')).toBe('idle')
    expect(mocks.binary.stop).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('pauses only rendering while binary acquisition remains active', async () => {
    vi.useFakeTimers()
    mocks.status = {
      running: true,
      numeric_channels: ['temp'],
      down_buffers: [],
    }
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    mocks.dash.state.value = 'running'
    await flushPromises()
    mocks.binary.start.mockClear()
    mocks.binary.stop.mockClear()

    await wrapper.get('[data-testid=channel-pause]').trigger('click')
    expect(mocks.scheduler.stop).toHaveBeenCalled()
    expect(mocks.dash.pause).not.toHaveBeenCalled()
    expect(mocks.binary.stop).not.toHaveBeenCalled()
    mocks.binary.rttLines.value = {
      type: 'rtt-lines', sequence: 1n,
      lines: [{ timestampNs: 1n, level: 'raw', text: 'paused-line' }],
    }
    await nextTick()
    vi.advanceTimersByTime(100)
    await nextTick()
    expect((wrapper.findComponent({ name: 'VirtualLogPanel' }).vm as any).retainedCount).toBe(0)

    await wrapper.get('[data-testid=channel-pause]').trigger('click')
    expect(mocks.scheduler.start).toHaveBeenCalled()
    expect(mocks.scheduler.invalidate).toHaveBeenCalledWith('data')
    expect(mocks.dash.resume).not.toHaveBeenCalled()
    expect(mocks.binary.start).not.toHaveBeenCalled()
    mocks.binary.rttLines.value = {
      type: 'rtt-lines', sequence: 2n,
      lines: [{ timestampNs: 2n, level: 'raw', text: 'resumed-line' }],
    }
    await nextTick()
    vi.advanceTimersByTime(100)
    await nextTick()
    expect((wrapper.findComponent({ name: 'VirtualLogPanel' }).vm as any).retainedCount).toBe(2)
    wrapper.unmount()
  })

  it('ignores an in-flight envelope that arrives after render pause', async () => {
    const clearRect = vi.fn()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      setTransform: vi.fn(), clearRect, beginPath: vi.fn(), moveTo: vi.fn(),
      lineTo: vi.fn(), stroke: vi.fn(), strokeStyle: '',
    } as unknown as CanvasRenderingContext2D)
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    mocks.dash.state.value = 'running'
    await nextTick()

    await wrapper.get('[data-testid=channel-pause]').trigger('click')
    mocks.binary.envelope.value = {
      type: 'render-envelope', requestId: 0, channelCount: 1, pointCount: 2,
      values: Float32Array.of(1, 2).buffer,
      channelOffsets: Uint32Array.of(0, 2).buffer,
    }
    await nextTick()

    expect(clearRect).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('bounds an accelerated RTT record to Worker to VirtualLog pipeline at 5000 lines', async () => {
    vi.useFakeTimers()
    const wrapper = mount(RttViewTab, { props: { deviceConnected: true } })
    await wrapper.get('[data-testid="rtt-log-mode"]').trigger('click')
    const lineCount = 6000
    const encoder = new TextEncoder()
    const encoded = Array.from({ length: lineCount }, (_, index) => encoder.encode(`line-${index + 1}`))
    const payload = new Uint8Array(encoded.reduce((size, line) => size + 13 + line.length, 0))
    const payloadView = new DataView(payload.buffer)
    let offset = 0
    encoded.forEach((line, index) => {
      payloadView.setBigUint64(offset, BigInt(index + 1), true)
      payloadView.setUint8(offset + 8, 0)
      payloadView.setUint32(offset + 9, line.length, true)
      payload.set(line, offset + 13)
      offset += 13 + line.length
    })
    const buffer = new ArrayBuffer(36 + payload.byteLength)
    const bytes = new Uint8Array(buffer)
    const view = new DataView(buffer)
    bytes.set([0x4d, 0x4b, 0x53, 0x54])
    view.setUint8(4, 1)
    view.setUint8(5, StreamType.RTT_RAW)
    view.setUint8(6, 1)
    view.setUint8(7, 36)
    view.setUint32(8, StreamType.RTT_RAW, true)
    view.setBigUint64(12, 1n, true)
    view.setBigUint64(20, BigInt(lineCount), true)
    view.setUint32(28, lineCount, true)
    view.setUint32(32, payload.byteLength, true)
    bytes.set(payload, 36)
    const decoder = new StreamDecoder(message => {
      if (message.type === 'rtt-lines') mocks.binary.rttLines.value = message
    })
    decoder.handle({ type: 'configure', capacity: 200_000, channelCount: 1 })
    decoder.handle({
      type: 'frame', buffer, connectionGeneration: 1, frameTicket: 1,
    })
    await nextTick()
    vi.advanceTimersByTime(100)
    await nextTick()

    const panel = wrapper.findComponent({ name: 'VirtualLogPanel' })
    expect((panel.vm as any).retainedCount).toBe(5000)
    expect((panel.vm as any).firstLineNumber).toBe(1001)
    expect(panel.findAll('.virtual-log-row').length).toBeLessThan(40)
    wrapper.unmount()
  })
})
