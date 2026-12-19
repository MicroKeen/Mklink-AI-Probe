import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { setLanguage } from '../../composables/useLanguage'
import ConnectionClockControl from './ConnectionClockControl.vue'

const clocks = [1000, 5000, 10000, 20000, 50000, 100000, 200000, 500000,
  1000000, 2000000, 5000000, 10000000, 20000000, 30000000]
function initial() {
  return { connected: true, device_generation: 7, interface: 'SWD', clocks_hz: clocks,
    clock_source: 'v3-advertised', requested_hz: 10000000, configured_hz: 10000000,
    applied_hz: 10000000 as number | null, apply_state: 'applied', migration: null as null | { from_hz: number; to_hz: number; pending: boolean } }
}
function response(value: unknown, ok = true) { return { ok, statusText: ok ? 'OK' : 'Conflict', json: async () => value } }
let data: ReturnType<typeof initial>
let post: (body: { clock_hz: number; save: boolean }) => Promise<unknown>
let requests: ReturnType<typeof vi.fn>
const wrappers: ReturnType<typeof mount>[] = []
async function setup() {
  const wrapper = mount(ConnectionClockControl, { props: { deviceConnected: true, deviceGeneration: 7 } })
  wrappers.push(wrapper)
  await flushPromises()
  return wrapper
}
async function apply(wrapper: ReturnType<typeof mount>, hz: number) {
  await wrapper.get('#connection-clock-hz').setValue(String(hz))
  await flushPromises()
}

beforeEach(() => {
  vi.useFakeTimers()
  data = initial()
  post = async body => {
    data = { ...data, requested_hz: body.clock_hz, configured_hz: body.clock_hz,
      applied_hz: body.clock_hz, apply_state: 'applied', migration: null }
    return response(data)
  }
  requests = vi.fn(async (_url: string, init?: RequestInit) => init?.method === 'POST'
    ? post(JSON.parse(String(init.body))) : response(structuredClone(data)))
  vi.stubGlobal('fetch', requests)
})
afterEach(() => {
  wrappers.splice(0).forEach(w => w.unmount())
  setLanguage('zh')
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('shared connection clock', () => {
  it('saves the clock without attempting a write when the probe port is disabled', async () => {
    Object.assign(data, { clock_deferred: true, active_interface: 'unknown', custom_range_hz: [1, 10_000_000],
      configured_hz: null, applied_hz: null, apply_state: 'unknown' })
    requests.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        data.requested_hz = 1234567
        return response({ clock_interface: 'SWD', swd_clock: '1234567' })
      }
      return response(structuredClone(data))
    })
    const wrapper = await setup()
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('配置：10 MHz')
    expect(wrapper.text()).not.toMatch(/未确认|已应用/)
    expect(wrapper.get('[data-testid="target-board-missing"]').text()).toBe('下载器已连接，未检测到目标板。请检查目标板供电和接线后重新连接。')
    await wrapper.get('input[data-testid="swd-clock"]').setValue('1234567')
    const button = wrapper.get('[data-testid="apply-connection-clock"]')
    expect(button.text()).toBe('保存')
    await button.trigger('click')
    await flushPromises()
    const writes = requests.mock.calls.filter(([, init]) => init?.method && init.method !== 'GET')
    expect(writes).toHaveLength(1)
    expect(writes[0][0]).toMatch(/[/]api[/]config$/)
    expect(writes[0][1].method).toBe('PUT')
    expect(JSON.parse(writes[0][1].body)).toEqual({ clock_interface: 'SWD', clock_hz: 1234567 })
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('配置：1.234567 MHz')
    expect(wrapper.get('[role="status"]').text()).toContain('未检测到目标板')
    expect(wrapper.text()).not.toMatch(/未确认|已应用/)
  })

  it('only shows the missing board hint while the connected probe reports a disabled port', async () => {
    setLanguage('en')
    Object.assign(data, { clock_deferred: true, connected: false, configured_hz: null, applied_hz: null, apply_state: 'unknown' })
    const wrapper = await setup()
    const hint = () => wrapper.find('[data-testid="target-board-missing"]')
    expect(hint().exists()).toBe(false)
    data.connected = true
    await vi.advanceTimersByTimeAsync(1000)
    expect(hint().text()).toContain('No target board detected')
    await wrapper.setProps({ deviceConnected: false })
    await flushPromises()
    expect(hint().exists()).toBe(false)
    data = { ...initial(), device_generation: 8 }
    await wrapper.setProps({ deviceConnected: true, deviceGeneration: 8 })
    await flushPromises()
    expect(hint().exists()).toBe(false)
    expect(wrapper.text()).toContain('Applied: 10 MHz')
  })

  it('preserves a genuine clock error on an active debug port', async () => {
    Object.assign(data, { clock_deferred: false, configured_hz: null, applied_hz: null, apply_state: 'unknown',
      warning: 'Probe did not acknowledge a unique clock setting' })
    const wrapper = await setup()
    expect(wrapper.find('[data-testid="target-board-missing"]').exists()).toBe(false)
    expect(wrapper.get('[role="status"]').text()).toContain('Probe did not acknowledge')
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('未确认')
  })

  it('accepts a custom native SWD rate only on explicit submission', async () => {
    Object.assign(data, { custom_range_hz: [1, 10_000_000] })
    const wrapper = await setup()
    const input = wrapper.get('input[data-testid="swd-clock"]')
    const writes = () => requests.mock.calls.filter(([, init]) => init?.method === 'POST')
    await input.setValue('10000001')
    await input.trigger('keydown.enter')
    expect(writes()).toHaveLength(0)
    expect(wrapper.get('[data-testid="apply-connection-clock"]').attributes('disabled')).toBeDefined()
    await input.setValue('1234567')
    expect(writes()).toHaveLength(0)
    await wrapper.get('[data-testid="apply-connection-clock"]').trigger('click')
    await flushPromises()
    expect(writes()).toHaveLength(1)
    expect(JSON.parse(writes()[0][1].body).clock_hz).toBe(1234567)
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('1.234567 MHz')
  })

  it('keeps sleep access off the local connection page', async () => {
    Object.assign(data, { sleep_access_supported: true })
    expect((await setup()).find('[data-testid="sleep-access"]').exists()).toBe(false)
  })
  it.each([['SWD', 'legacy'], ['JTAG', 'hpm-profiles']])('explains the compatible clock range on a connected %s probe', async (mode, source) => {
    Object.assign(data, { interface: mode, active_interface: mode, clock_source: source,
      clocks_hz: [4000000,10000000,20000000,30000000] })
    const wrapper = await setup()
    const limits = wrapper.get('[data-testid="clock-range-limited"]')
    expect(limits.text()).toContain('兼容档位')
    expect(limits.find('button, a').exists()).toBe(false)
    expect(limits.text()).not.toContain('升级')
    expect(requests.mock.calls.every(([, init]) => !init?.method)).toBe(true)
  })

  it.each(['offline', 'modern', 'other-interface'])('does not misidentify %s as outdated firmware', async state => {
    if (state === 'offline') Object.assign(data, { connected:false, clock_source:'configuration' })
    if (state === 'other-interface') Object.assign(data, { interface:'JTAG', active_interface:'SWD', clock_source:'hpm-profiles' })
    const wrapper = mount(ConnectionClockControl, { props: { deviceConnected: state !== 'offline' } })
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.find('[data-testid="clock-range-limited"]').exists()).toBe(false)
  })

  it('uses all advertised V3 clocks, including kHz, without a manual frequency field', async () => {
    const wrapper = await setup()
    expect(wrapper.findAll('input').length).toBe(0)
    expect(wrapper.findAll('#connection-clock-hz option').map(o => Number(o.attributes('value')))).toEqual(clocks)
    await apply(wrapper, 5000)
    const request = requests.mock.calls.find(([, init]) => init?.method === 'POST')![1]
    expect(JSON.parse(request.body)).toEqual({ interface: 'SWD', clock_hz: 5000, save: true })
    expect(new Headers(request.headers).get('X-MKLink-Device-Generation')).toBe('7')
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('已应用：5 kHz')
  })

  it('preserves the old 4 MHz setting until an explicit migration is acknowledged', async () => {
    Object.assign(data, { requested_hz: 4000000, configured_hz: 4000000, applied_hz: 4000000,
      migration: { from_hz: 4000000, to_hz: 2000000, pending: true } })
    const wrapper = await setup()
    expect(wrapper.get('[data-testid="clock-migration"]').text()).toContain('请选择 2 MHz')
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('4000000')
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('4 MHz')
    expect(requests.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
    expect(wrapper.get('option[value="4000000"]').attributes('disabled')).toBeDefined()
    await apply(wrapper, 2000000)
    expect(wrapper.text()).toContain('已迁移到 2 MHz')
    expect(wrapper.find('[data-testid="clock-migration"]').exists()).toBe(false)
  })

  it('applies an advertised 4 MHz choice exactly without requesting migration', async () => {
    Object.assign(data, { clocks_hz: [...clocks, 4000000].sort((a, b) => a - b) })
    const wrapper = await setup()
    expect(wrapper.get('option[value="4000000"]').attributes('disabled')).toBeUndefined()
    await apply(wrapper, 4000000)
    const posts = requests.mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts).toHaveLength(1)
    expect(JSON.parse(posts[0][1].body)).toEqual({ interface: 'SWD', clock_hz: 4000000, save: true })
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('已应用：4 MHz')
    expect(wrapper.find('[data-testid="clock-migration"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('已迁移到 2 MHz')
  })

  it('does not describe a configured clock as applied or retry it automatically', async () => {
    post = async body => {
      data = { ...data, configured_hz: body.clock_hz, requested_hz: body.clock_hz, applied_hz: null, apply_state: 'configured' }
      return response(data)
    }
    const wrapper = await setup()
    await apply(wrapper, 2000000)
    await vi.advanceTimersByTimeAsync(3000)
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('已保存，待应用：2 MHz')
    expect(wrapper.text()).toContain('退出 Keil 调试')
    expect(requests.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  })

  it.each(['busy', 'lost', 'unconfirmed'])('preserves truthful status after %s and never stops or repeats a request', async failure => {
    post = async () => {
      if (failure === 'lost') throw new TypeError('Response lost')
      return failure === 'busy' ? response({ detail: { busy: ['rtt', 'systemview'] } }, false)
        : response({ clock_hz: 2000000 })
    }
    const wrapper = await setup()
    await apply(wrapper, 2000000)
    await vi.advanceTimersByTimeAsync(3000)
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('已应用：10 MHz')
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('2000000')
    expect(requests.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
    expect(requests.mock.calls.every(([url]) => !url.includes('/stop'))).toBe(true)
    if (failure === 'busy') expect(wrapper.text()).toContain('原任务保持运行')
  })

  it('tracks external changes without overwriting an unapplied choice', async () => {
    const wrapper = await setup()
    // Another client may apply without changing the persisted default.
    data = { ...data, configured_hz: 30000000, applied_hz: 30000000 }
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('30000000')
    post = async () => response({ detail: { busy: ['rtt'] } }, false)
    await wrapper.get('#connection-clock-hz').setValue('2000000')
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('2000000')
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('30 MHz')
  })

  it('clears a transient polling failure after status becomes available again', async () => {
    requests.mockRejectedValueOnce(new Error('Temporary status failure'))
    const wrapper = await setup()
    expect(wrapper.text()).toContain('Temporary status failure')
    await vi.advanceTimersByTimeAsync(1000)
    expect(wrapper.text()).not.toContain('Temporary status failure')
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('10 MHz')
  })

  it('does not apply a late old-device result to a new HPM selection', async () => {
    let finish!: (value: unknown) => void
    post = () => new Promise(resolve => { finish = resolve })
    const wrapper = await setup()
    await apply(wrapper, 2000000)
    Object.assign(data, { device_generation: 8, interface: 'JTAG', clock_source: 'hpm-profiles',
      clocks_hz: [4000000, 10000000, 20000000, 30000000], configured_hz: 4000000, applied_hz: 4000000, requested_hz: 4000000 })
    await wrapper.setProps({ deviceGeneration: 8 })
    await flushPromises()
    finish(response({ ...initial(), configured_hz: 2000000 }))
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('4000000')
    expect(wrapper.findAll('option').map(o => o.attributes('value'))).not.toContain('2000000')
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('4 MHz')
  })

  it('does not invent a confirmed clock from a saved request or after disconnecting', async () => {
    Object.assign(data, { configured_hz: null, applied_hz: null, apply_state: 'unknown' })
    const wrapper = await setup()
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toContain('未确认')
    data.connected = false
    await wrapper.setProps({ deviceConnected: false })
    await flushPromises()
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('连接时使用：10 MHz')
    expect(wrapper.find('[data-testid="apply-connection-clock"]').exists()).toBe(false)
  })

  it('defaults to 10 MHz and saves a disconnected selection in the connection configuration', async () => {
    const offline = { ...initial(), connected: false, requested_hz: null as number | null,
      configured_hz: null, applied_hz: null, apply_state: 'unknown',
      clock_source: 'configuration', clocks_hz: clocks }
    requests.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        offline.requested_hz = Number(body.clock_hz)
        return response({ clock_interface: body.clock_interface, swd_clock: String(body.clock_hz) })
      }
      return response(structuredClone(offline))
    })
    const wrapper = mount(ConnectionClockControl, { props: { deviceConnected: false } })
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('10000000')
    expect(wrapper.findAll('#connection-clock-hz option').map(o => Number(o.attributes('value')))).toEqual(clocks)
    expect(requests.mock.calls.every(([, init]) => !init?.method)).toBe(true)
    await apply(wrapper, 5000)
    const writes = requests.mock.calls.filter(([, init]) => init?.method)
    expect(writes).toHaveLength(1)
    expect(writes[0]![0]).toContain('/api/config')
    expect(writes[0]![1]!.method).toBe('PUT')
    expect(JSON.parse(String(writes[0]![1]!.body))).toEqual({ clock_interface: 'SWD', clock_hz: 5000 })
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('连接时使用：5 kHz')
    expect(wrapper.emitted('busy')).toEqual([[true], [false]])
  })

  it('prevents changes while the parent is saving or switching devices', async () => {
    const wrapper = await setup()
    await wrapper.setProps({ disabled: true })
    expect(wrapper.get('#connection-clock-hz').attributes('disabled')).toBeDefined()
    await wrapper.get('#connection-clock-hz').trigger('change')
    expect(requests.mock.calls.some(([, init]) => init?.method)).toBe(false)
  })

  it('keeps SWD and JTAG clocks separate and never applies the inactive interface', async () => {
    const snapshot = { ...initial(), active_interface: 'SWD', selected_interface: 'SWD', interfaces: {
      SWD: { clocks_hz: clocks, clock_source: 'swd-advertised', requested_hz: 2000000 },
      JTAG: { clocks_hz: [4000000,10000000,20000000,30000000], clock_source: 'hpm-profiles', requested_hz: 10000000 },
    } }
    requests.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        snapshot.selected_interface = body.clock_interface
        const mode = body.clock_interface as 'SWD' | 'JTAG'
        if (body.clock_hz) snapshot.interfaces[mode].requested_hz = body.clock_hz
        return response({ clock_interface: mode, swd_clock: String(snapshot.interfaces.SWD.requested_hz),
          jtag_clock: String(snapshot.interfaces.JTAG.requested_hz) })
      }
      return response(structuredClone(snapshot))
    })
    const wrapper = await setup()
    await wrapper.get('#connection-clock-interface').setValue('JTAG')
    await flushPromises()
    expect(wrapper.findAll('#connection-clock-hz option').map(o => Number(o.attributes('value'))))
      .toEqual([4000000,10000000,20000000,30000000])
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('10000000')
    await apply(wrapper, 20000000)
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('已保存：20 MHz')
    expect(wrapper.text()).toContain('当前接口：SWD')
    await wrapper.get('#connection-clock-interface').setValue('SWD')
    await flushPromises()
    expect(wrapper.findAll('#connection-clock-hz option')).toHaveLength(14)
    await wrapper.get('#connection-clock-interface').setValue('JTAG')
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-hz').element.value).toBe('20000000')
    expect(snapshot.interfaces.SWD.requested_hz).toBe(2000000)
    expect(requests.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
    const writes = requests.mock.calls.filter(([, init]) => init?.method === 'PUT').map(([, init]) => JSON.parse(String(init.body)))
    expect(writes).toEqual([{ clock_interface: 'JTAG' }, { clock_interface: 'JTAG', clock_hz: 20000000 },
      { clock_interface: 'SWD' }, { clock_interface: 'JTAG' }])
  })

  it('saves only when the current probe interface is unconfirmed', async () => {
    Object.assign(data, { active_interface: 'unknown', configured_hz: null })
    requests.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') return response({ clock_interface: 'SWD', swd_clock: '2000000' })
      return response(structuredClone(data))
    })
    const wrapper = await setup()
    await apply(wrapper, 2000000)
    expect(requests.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
    expect(wrapper.text()).toContain('当前接口：未确认')
  })

  it('uses fourteen JTAG options only when advertised by the backend', async () => {
    Object.assign(data, { interface:'JTAG', clock_source:'jtag-advertised' })
    const wrapper = await setup()
    expect(wrapper.get<HTMLSelectElement>('#connection-clock-interface').element.value).toBe('JTAG')
    expect(wrapper.findAll('#connection-clock-hz option')).toHaveLength(14)
    await apply(wrapper, 5000)
    const request = requests.mock.calls.find(([, init]) => init?.method === 'POST')![1]
    expect(JSON.parse(request.body)).toEqual({ interface:'JTAG', clock_hz:5000, save:true })
    expect(wrapper.get('[data-testid="connection-clock-state"]').text()).toBe('已应用：5 kHz')
  })
})
