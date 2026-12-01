import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setLanguage } from '../../composables/useLanguage'
import ProbeSettingsPanel from './ProbeSettingsPanel.vue'

enableAutoUnmount(afterEach)
beforeEach(() => setLanguage('en'))
afterEach(() => { vi.unstubAllGlobals(); setLanguage('zh') })
const ack = { acknowledged: true, code: 0, ok: true }
const measured = { voltage_mv: 3301, current_ma: null, power_mw: null, current_supported: false, sample_age_ms: 7 }
const reply = (value: unknown) => ({ ok: true, json: async () => value })
const button = (name: string) => `[data-testid="${name}"]`
const props = {
  probeId: 'usb-1', generation: 4, stable: true, present: true, connected: true, busy: false, remote: false, alias: 'Bench', port: '/dev/acm1',
  settings: { product: 'V3', firmware_version: 'V3.7.2', power_control: true, power_read: true },
}

async function openPanel(overrides: Partial<typeof props> = {}) {
  const wrapper = mount(ProbeSettingsPanel, { props: { ...props, ...overrides } })
  return wrapper
}

it('performs no probe I/O on navigation or selection and leaves capability-gated parameters read-only', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel()
  expect(wrapper.get(button('probe-summary')).text()).toBe('V3 · Firmware 3.7.2 · /dev/acm1')
  const details = wrapper.get(button('bound-probe')).get('details')
  expect(details.attributes('open')).toBeUndefined()
  expect(details.text()).toContain('usb-1')
  expect(wrapper.text()).toContain('Capability not reported')
  expect(wrapper.text()).not.toContain('Brightness')
  await wrapper.setProps({ settings: { ...props.settings, brightness: true } })
  expect(wrapper.text()).not.toContain('Brightness')
  await wrapper.setProps({ settings: { product: 'V4', power_control: false, startup: true, brightness: true, buzzer: false } })
  expect(wrapper.text()).toContain('Brightness')
  expect(wrapper.text()).toContain('client support pending')
  expect(wrapper.text()).toContain('Unsupported by this firmware')
  expect(wrapper.text()).not.toContain('Buzzer')
  expect(wrapper.find(button('power-on')).exists()).toBe(false)
  expect(wrapper.find(button('power-read')).exists()).toBe(false)
  expect(fetch).not.toHaveBeenCalled()
})

it('requires an exact voltage, a separate 5 V acknowledgement, and final device-specific confirmation', async () => {
  const fetch = vi.fn().mockResolvedValue(reply(ack))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel()
  const on = wrapper.get(button('power-on'))
  expect(on.attributes('disabled')).toBeDefined()
  await wrapper.get(button('settings-voltage')).setValue('5000')
  expect(on.attributes('disabled')).toBeDefined()
  await wrapper.get(button('confirm-5v')).setValue(true)
  await on.trigger('click')
  expect(wrapper.get('[role=alertdialog]').text()).toContain('usb-1')
  expect(wrapper.get('[role=alertdialog]').text()).toContain('5000 mV')
  await wrapper.get(button('confirmation-cancel')).trigger('click')
  expect(fetch).not.toHaveBeenCalled()
  await on.trigger('click')
  await wrapper.get(button('confirmation-accept')).trigger('click')
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(1)
  const [url, options] = fetch.mock.calls[0]
  expect(url).toMatch(/\/api\/probe\/set-power-on$/)
  expect(options.headers).toMatchObject({ 'X-MKLink-Probe': 'usb-1', 'X-MKLink-Device-Generation': '4' })
  expect(JSON.parse(options.body)).toEqual({ confirm_user: true, expected_probe_id: 'usb-1', voltage_mv: 5000, confirm_5v: true })
  expect(wrapper.get('[role=status]').text()).toMatch(/acknowledged/)
  expect(wrapper.find(button('power-result')).exists()).toBe(false)
  expect(on.attributes('disabled')).toBeDefined()
})

it('does not claim success for a nonzero firmware status, or interpret missing telemetry as zero', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(reply({ ...ack, code: -1 })).mockResolvedValueOnce(reply(measured))
    .mockResolvedValueOnce(reply({ ...measured, voltage_mv: 0 })).mockResolvedValueOnce(reply({ voltage_mv: 0 }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel()
  await wrapper.get(button('power-off')).trigger('click')
  await wrapper.get(button('confirmation-accept')).trigger('click')
  await flushPromises()
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ expected_probe_id: 'usb-1', confirm_user: true })
  expect(wrapper.get('[role=alert]').text()).toContain('-1')
  expect(wrapper.find('[role=status]').exists()).toBe(false)
  await wrapper.get(button('power-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(button('power-result')).text()).toContain('3301 mV')
  expect(wrapper.get(button('power-result')).findAll('dt').map(item => item.text())).toEqual(['Voltage'])
  await wrapper.get(button('power-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(button('power-result')).text()).toContain('0 mV')
  await wrapper.get(button('power-read')).trigger('click')
  await flushPromises()
  expect(wrapper.find(button('power-result')).exists()).toBe(false)
  expect(wrapper.get('[role=alert]').text()).toContain('Incomplete')
})

it('reflects the new binding and drops delayed results across disconnect and same-ID reconnect', async () => {
  let finish!: (response: ReturnType<typeof reply>) => void
  const fetch = vi.fn(() => new Promise<ReturnType<typeof reply>>(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel()
  await wrapper.get(button('power-read')).trigger('click')
  await wrapper.setProps({ connected: false })
  await wrapper.setProps({ connected: true, generation: 5 })
  finish(reply(measured))
  await flushPromises()
  expect(wrapper.find(button('power-result')).exists()).toBe(false)
  await wrapper.get(button('power-off')).trigger('click')
  await wrapper.setProps({ probeId: 'usb-2' })
  expect(wrapper.find('[role=alertdialog]').exists()).toBe(false)
  expect(wrapper.get(button('bound-probe')).text()).toContain('usb-2')
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('blocks remote and busy sessions, including a capture starting while a write awaits confirmation', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel({ remote: true })
  expect(wrapper.get(button('power-off')).attributes('disabled')).toBeDefined()
  expect(wrapper.get(button('power-read')).attributes('disabled')).toBeDefined()
  await wrapper.setProps({ remote: false })
  await wrapper.get(button('power-off')).trigger('click')
  await wrapper.setProps({ busy: true })
  expect(wrapper.find('[role=alertdialog]').exists()).toBe(false)
  expect(wrapper.get(button('power-off')).attributes('disabled')).toBeDefined()
  expect(fetch).not.toHaveBeenCalled()
})

it('queries a targetless local probe only after selection and an explicit click, then reuses capabilities until the binding changes', async () => {
  const settings = { ...props.settings, startup: true }
  const fetch = vi.fn().mockResolvedValueOnce(reply(settings)).mockResolvedValueOnce(reply(measured))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel({ connected: false })
  expect(wrapper.find(button('power-on')).exists()).toBe(false)
  expect(wrapper.find(button('startup-read')).exists()).toBe(false)
  expect(fetch).not.toHaveBeenCalled()
  await wrapper.get(button('settings-identity')).trigger('click'); await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0][0]).toBe('/api/runtime/control/startup-config/identity')
  expect(fetch.mock.calls[0][1].headers).toMatchObject({ 'X-MKLink-Probe': 'usb-1', 'X-MKLink-Device-Generation': '4' })
  expect(wrapper.get(button('startup-read')).attributes('disabled')).toBeUndefined()
  await wrapper.setProps({ settings: {} as typeof props.settings })
  expect(wrapper.get(button('power-off')).attributes('disabled')).toBeUndefined()
  await wrapper.get(button('power-read')).trigger('click'); await flushPromises()
  expect(wrapper.get(button('power-result')).text()).toContain('3301 mV')
  await wrapper.setProps({ connected: true })
  await wrapper.setProps({ connected: false })
  expect(wrapper.find(button('power-read')).exists()).toBe(false)
  expect(wrapper.find(button('settings-identity')).exists()).toBe(true)
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('rejects late identity results after an unplug and blocks remote targetless probes', async () => {
  let finish!: (value: ReturnType<typeof reply>) => void
  const fetch = vi.fn(() => new Promise<ReturnType<typeof reply>>(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel({ connected: false })
  await wrapper.get(button('settings-identity')).trigger('click')
  await wrapper.setProps({ present: false })
  expect(wrapper.find(button('bound-probe')).exists()).toBe(false)
  await wrapper.setProps({ present: true, generation: 5, remote: true })
  finish(reply(props.settings)); await flushPromises()
  expect(wrapper.find(button('power-read')).exists()).toBe(false)
  expect(wrapper.get(button('settings-identity')).attributes('disabled')).toBeDefined()
  expect(fetch).toHaveBeenCalledTimes(1)
})


it('allows reads on a targetless serial-less device and blocks power writes and editing saved startup values', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(reply({ ...props.settings, startup: true }))
    .mockResolvedValueOnce(reply({ source: 'new', vout_mv: 3333, auto_scan: true, revision: 'a'.repeat(64) }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await openPanel({ stable: false, connected: false })
  expect(wrapper.text()).toContain('lacks a unique USB serial number')
  await wrapper.get(button('settings-identity')).trigger('click')
  await flushPromises()
  expect(wrapper.get(button('power-off')).attributes('disabled')).toBeDefined()
  expect(wrapper.get(button('power-read')).attributes('disabled')).toBeUndefined()
  await wrapper.get(button('startup-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(button('startup-voltage')).attributes('disabled')).toBeDefined()
  expect(wrapper.get(button('startup-scan')).attributes('disabled')).toBeDefined()
  expect(wrapper.get(button('startup-save')).attributes('disabled')).toBeDefined()
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('keeps supported current and power fields visible when the probe reports no samples', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply({ ...measured, current_supported: true })))
  const wrapper = await openPanel()
  await wrapper.get(button('power-read')).trigger('click')
  await flushPromises()
  const result = wrapper.get(button('power-result'))
  expect(result.findAll('dt').map(field => field.text())).toEqual(['Voltage', 'Current', 'Power'])
  expect(result.findAll('dd').map(field => field.text())).toEqual(['3301 mV', 'No measurement', 'No measurement'])
})
