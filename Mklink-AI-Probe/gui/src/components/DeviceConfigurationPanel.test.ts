import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import DeviceConfigurationPanel from './DeviceConfigurationPanel.vue'
import { useMklinkApi } from '../composables/useMklinkApi'

const props = { partNumber: 'HPM5301', model: 'V4', unlockBeforeDownload: false, lockAfterDownload: false }
const description = { kind: 'otp', read_supported: true, reason: '只读', fields: [
  { id: 'USB_VID', label: 'USB VID', description: '厂商标识', bit_width: 16, current: null, shadow: null },
] }
const response = (data: unknown, ok = true) => ({ ok, json: async () => data })
afterEach(() => vi.unstubAllGlobals())

describe('DeviceConfigurationPanel', () => {
  it('drops OTP snapshots and confirmed plans when the connection changes', async () => {
    let connected = true
    const fetch = vi.fn(async (url: string) => {
      if (url.endsWith('/status')) return response({ connected, port: 'test', idcode: 'same-chip-family' })
      if (url.endsWith('/hpm-user-otp/read')) return response({ words: [{ word:69,current:0,shadow:0,locked:false }] })
      if (url.endsWith('/hpm-user-otp/plan')) return response({ word:69,expected:0,desired:1,delta:1,script:'old target plan' })
      return response(description)
    })
    vi.stubGlobal('fetch', fetch)
    const api = useMklinkApi()
    await api.refreshStatus()
    const wrapper = mount(DeviceConfigurationPanel, { props })
    await flushPromises()
    await wrapper.get('[data-testid=otp-read]').trigger('click'); await flushPromises()
    await wrapper.get('[aria-label="OTP desired value"]').setValue('1')
    await wrapper.get('[data-testid=otp-plan]').trigger('click'); await flushPromises()
    await wrapper.get('[data-testid=otp-confirm]').setValue(true)
    expect(wrapper.text()).toContain('old target plan')
    await api.refreshStatus(); await flushPromises()
    expect(wrapper.text()).toContain('old target plan')
    expect(wrapper.get('[data-testid=otp-program]').attributes('disabled')).toBeUndefined()
    connected = false
    await api.refreshStatus(); await flushPromises()
    expect(wrapper.text()).not.toContain('old target plan')
    expect(wrapper.find('[data-testid=otp-program]').exists()).toBe(false)
    expect(wrapper.get('[data-testid=otp-plan]').attributes('disabled')).toBeDefined()
    expect(wrapper.emitted('update:changes')?.at(-1)).toEqual([{}])
    wrapper.unmount()
  })
  it('edits reversible fields, clears changes to preserve, and displays ARM shadows', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({ kind: 'option_bytes', read_supported: true,
      shadow_supported: true, reason: 'STM32F103', fields: [
        { id: 'RDP', current: 'unprotected', shadow: null },
        { id: 'DATA0', current: 255, shadow: 90, bit_width: 8, writable: true },
        { id: 'WDG_SW', current: 1, shadow: 1, bit_width: 1, writable: true },
      ] })))
    const wrapper = mount(DeviceConfigurationPanel, { props: { ...props, partNumber: 'STM32F103xE',
      hasFirmware: false, changes: { DATA0: '0x5A' } } })
    await flushPromises()
    expect(wrapper.text()).toContain('0x5A')
    expect(wrapper.get('[data-testid="configuration-plan"]').text()).toBe('执行顺序 · 写入选项字节')
    expect(wrapper.get('[data-testid="configuration-plan"]').text()).not.toContain('烧录固件')
    expect(wrapper.find('[aria-label="RDP"]').exists()).toBe(false)
    await wrapper.get('[aria-label="WDG_SW"]').setValue('1')
    expect(wrapper.emitted('update:changes')?.at(-1)).toEqual([{ DATA0: '0x5A', WDG_SW: '1' }])
    await wrapper.get('[aria-label="DATA0"]').setValue('')
    expect(wrapper.emitted('update:changes')?.at(-1)).toEqual([{}])
    wrapper.unmount()
  })
  it('loads descriptions without reading hardware and keeps fuse and shadow distinct', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(response(description)).mockResolvedValueOnce(response({
      ...description, read_at: '2026-09-11T00:00:00Z', fields: [{ ...description.fields[0], current: 0x1234, shadow: 0x5678 }],
    }))
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(DeviceConfigurationPanel, { props })
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(fetch.mock.calls[0]![1].method).toBe('GET')
    await wrapper.get('[data-testid="configuration-read"]').trigger('click')
    await flushPromises()
    expect(fetch.mock.calls[1]![1].method).toBe('POST')
    expect(wrapper.text()).toContain('0x1234')
    expect(wrapper.text()).toContain('0x5678')
    expect(wrapper.get('[data-testid="configuration-timestamp"]').text()).toContain('2026-09-11')
    expect(wrapper.findAll('.configuration-table input')).toHaveLength(0)
    expect(wrapper.find('[data-testid="hpm-user-otp"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('discards stale reads when changing chip and reports failures without showing zero', async () => {
    let finish!: (value: unknown) => void
    const fetch = vi.fn().mockResolvedValueOnce(response(description))
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce(response({ ...description, fields: [], read_supported: false }))
    vi.stubGlobal('fetch', fetch)
    const wrapper = mount(DeviceConfigurationPanel, { props })
    await flushPromises()
    await wrapper.get('button').trigger('click')
    await wrapper.setProps({ partNumber: 'HPM6200' })
    finish(response({ ...description, fields: [{ ...description.fields[0], current: 0x1234, shadow: 0x5678 }] }))
    await flushPromises()
    expect(wrapper.text()).not.toContain('0x1234')
    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('clears the last snapshot on read failure and shows the pending ARM actions separately', async () => {
    const snapshot = { ...description, kind: 'option_bytes', read_at: 'old', fields: [{ ...description.fields[0], id: 'RDP', current: 'unprotected' }] }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response(snapshot))
      .mockResolvedValueOnce(response({ detail: 'Device not connected' }, false)))
    const wrapper = mount(DeviceConfigurationPanel, { props: { ...props, partNumber: 'STM32F103C8', unlockBeforeDownload: true, lockAfterDownload: true } })
    await flushPromises()
    expect(wrapper.get('[data-testid="configuration-plan"]').text()).toContain('解锁并擦除 → 烧录固件 → 加锁')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Device not connected')
    expect(wrapper.find('[data-testid="configuration-timestamp"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('未保护')
    wrapper.unmount()
  })
  it('requests the selected native profile and emits a numeric H743 STOP value', async () => {
    const fetcher = vi.fn(async (_url: RequestInfo | URL) => new Response(JSON.stringify({
      kind: 'option_bytes', read_supported: true, register_options: true, shadow_supported: true,
      reason: '', fields: [{ id: 'FZ_IWDG_STOP', current: 1, shadow: 1, bit_width: 1, writable: true }],
    })))
    vi.stubGlobal('fetch', fetcher)
    const wrapper = mount(DeviceConfigurationPanel, { props: { ...props, partNumber: 'STM32H743IITx', taskFormat: 'mkp_v1' } })
    await flushPromises()
    expect(String(fetcher.mock.calls[0]?.[0])).toContain('task_format=mkp_v1')
    await wrapper.get('select[aria-label="FZ_IWDG_STOP"]').setValue('0')
    expect(wrapper.emitted('update:changes')?.at(-1)).toEqual([{ FZ_IWDG_STOP: 0 }])
    wrapper.unmount()
  })
  it('emits numeric STOP choices for a power-reloaded V4 option job', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => response({
      kind: 'option_bytes', read_supported: true, control_options: true, reason: '',
      fields: [{ id: 'nRST_STOP', bit_width: 1, writable: true, current: null }],
    })))
    const wrapper = mount(DeviceConfigurationPanel, { props: { ...props, partNumber: 'STM32F407VGTx', taskFormat: 'mkp_v1' } })
    await flushPromises()
    expect(wrapper.text()).toContain('恢复目标供电')
    await wrapper.get('[aria-label="nRST_STOP"]').setValue('1')
    expect(wrapper.emitted('update:changes')?.at(-1)).toEqual([{ nRST_STOP: 1 }])
    wrapper.unmount()
  })
})
