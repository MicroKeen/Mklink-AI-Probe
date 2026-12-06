import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setLanguage } from '../../composables/useLanguage'
import ProbeSettingsPanel from './ProbeSettingsPanel.vue'

enableAutoUnmount(afterEach)
beforeEach(() => setLanguage('en'))
afterEach(() => { vi.unstubAllGlobals(); setLanguage('zh') })
const saved = { source: 'new', vout_mv: 3300, auto_scan: false, revision: 'a'.repeat(64) }
const absent = { source: 'absent', vout_mv: null, auto_scan: null, revision: null }
const reply = (value: unknown, ok = true) => ({ ok, json: async () => value })
const id = (name: string) => `[data-testid="${name}"]`
async function connected() {
  const wrapper = mount(ProbeSettingsPanel, { props: {
    probeId: 'usb-1', generation: 8, stable: true, present: true, connected: true, busy: false, remote: false,
    settings: { startup: true, startup_record: true, product: 'V3', power_control: true, power_read: true },
  } })
  return wrapper
}

it('reads only on demand, distinguishes the current boot record from the saved file, and saves exact millivolts', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(reply({ source: 'legacy_py', vout_mv: null, auto_scan: true }))
    .mockResolvedValueOnce(reply(absent)).mockResolvedValueOnce(reply({ ...saved, vout_mv: 3333 }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  expect(fetch).not.toHaveBeenCalled()
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  await wrapper.get(id('boot-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(id('boot-result')).text()).toContain('Ran the legacy startup script')
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  await wrapper.get(id('startup-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(id('startup-save')).attributes('disabled')).toBeDefined()
  await wrapper.get(id('startup-voltage')).setValue('3333')
  expect(wrapper.get(id('startup-save')).attributes('disabled')).toBeDefined()
  await wrapper.get(id('startup-scan')).setValue('off')
  await wrapper.get(id('startup-save')).trigger('click')
  expect(wrapper.get('[role=alertdialog]').text()).toContain('usb-1')
  expect(wrapper.get('[role=alertdialog]').text()).toContain('3333 mV')
  await wrapper.get(id('confirmation-cancel')).trigger('click')
  expect(fetch).toHaveBeenCalledTimes(2)
  await wrapper.get(id('startup-save')).trigger('click')
  await wrapper.get(id('confirmation-accept')).trigger('click')
  await flushPromises()
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/runtime/control/startup-config/boot-record', '/api/runtime/control/startup-config/read', '/api/runtime/control/startup-config/save',
  ])
  const options = fetch.mock.calls[2][1]
  expect(options.headers).toMatchObject({ 'X-MKLink-Probe': 'usb-1', 'X-MKLink-Device-Generation': '8' })
  expect(JSON.parse(options.body)).toEqual({ expected_probe_id: 'usb-1', expected_config: absent, vout_mv: 3333, auto_scan: false, confirm_user: true })
  expect(wrapper.get('[role=status]').text()).toContain('next startup')
  expect(wrapper.get(id('boot-result')).text()).toContain('Ran the legacy startup script')
  expect(wrapper.get(id('startup-save')).attributes('disabled')).toBeDefined()
})

it('enforces 0 or 1201..5499 integer millivolts and requires renewed confirmation for any setting at 5000 mV or above', async () => {
  const fetch = vi.fn().mockResolvedValue(reply(saved))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  await wrapper.get(id('startup-read')).trigger('click')
  await flushPromises()
  const input = wrapper.get(id('startup-voltage'))
  const save = wrapper.get(id('startup-save'))
  for (const value of ['', '1', '1200', '5500', '3333.1', '3e3', '-1']) {
    await input.setValue(value)
    expect(save.attributes('disabled'), value).toBeDefined()
  }
  for (const value of ['0', '1201', '3333', '4999']) {
    await input.setValue(value)
    expect(save.attributes('disabled'), value).toBeUndefined()
  }
  await input.setValue('5000')
  expect(save.attributes('disabled')).toBeDefined()
  await wrapper.get(id('startup-high')).setValue(true)
  expect(save.attributes('disabled')).toBeUndefined()
  await input.setValue('5499')
  expect(save.attributes('disabled')).toBeDefined()
  await wrapper.get(id('startup-high')).setValue(true)
  await save.trigger('click')
  expect(wrapper.get('[role=alertdialog]').text()).toContain('5499 mV')
  await wrapper.setProps({ busy: true })
  expect(wrapper.find('[role=alertdialog]').exists()).toBe(false)
  expect(fetch).toHaveBeenCalledTimes(1)
  await wrapper.setProps({ busy: false })
  await save.trigger('click')
  await wrapper.get(id('confirmation-accept')).trigger('click'); await flushPromises()
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toMatchObject({ confirm_user: true, confirm_5v: true, vout_mv: 5499 })
})

it('clears write permission after malformed reads, I/O errors, and inconsistent save readback', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(reply(saved)).mockResolvedValueOnce(reply({ detail: 'corrupt file' }, false))
    .mockResolvedValueOnce(reply({ ...saved, auto_scan: 'false' })).mockResolvedValueOnce(reply(saved)).mockResolvedValueOnce(reply(saved))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  const read = wrapper.get(id('startup-read'))
  await read.trigger('click'); await flushPromises()
  expect(wrapper.find(id('startup-save')).exists()).toBe(true)
  await read.trigger('click'); await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('corrupt')
  expect(wrapper.get('[role=alert]').text()).toContain('USB volume')
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  await read.trigger('click'); await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('Invalid')
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  await read.trigger('click'); await flushPromises()
  await wrapper.get(id('startup-voltage')).setValue('3333')
  await wrapper.get(id('startup-save')).trigger('click')
  await wrapper.get(id('confirmation-accept')).trigger('click'); await flushPromises()
  expect(wrapper.find('[role=status]').exists()).toBe(false)
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  expect(wrapper.get('[role=alert]').text()).toContain('verify')
})

it('blocks other power changes during file I/O and discards delayed reads after a probe switch', async () => {
  let finish!: (value: ReturnType<typeof reply>) => void
  const fetch = vi.fn(() => new Promise<ReturnType<typeof reply>>(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  await wrapper.get(id('startup-read')).trigger('click')
  expect(wrapper.get(id('power-off')).attributes('disabled')).toBeDefined()
  await wrapper.setProps({ probeId: 'usb-2', generation: 9, remote: true })
  finish(reply(saved)); await flushPromises()
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  expect(wrapper.get(id('startup-read')).attributes('disabled')).toBeDefined()
  expect(fetch).toHaveBeenCalledTimes(1)
})

it.each([
  ['pending', '启动记录尚未就绪'], ['new', '已使用 MKLINK.CFG'], ['legacy_py', '已执行旧版启动脚本'],
  ['legacy_default', '已使用旧版缺省设置'], ['invalid', 'MKLINK.CFG 损坏，已关闭供电和自动扫描'],
  ['io_error', 'MKLINK.CFG 读取失败，已关闭供电和自动扫描'],
  ['legacy_vm_unavailable', '旧版启动脚本解释器不可用'],
])('renders boot source %s for a Chinese operator', async (source, label) => {
  setLanguage('zh')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply({ source, vout_mv: null, auto_scan: null })))
  const wrapper = await connected()
  await wrapper.get(id('boot-read')).trigger('click'); await flushPromises()
  expect(wrapper.get(id('boot-result')).text()).toContain(label)
  expect(wrapper.get(id('boot-result')).text()).toContain('未报告')
})

it.each([
  ['zh', '已使用固件出厂默认设置', '自动扫描 关闭', '保存将创建该文件'],
  ['en', 'Used firmware factory defaults', 'Auto scan Off', 'Saving creates the file'],
] as const)('shows the reported factory settings separately from the absent file in %s', async (language, source, scan, absentText) => {
  setLanguage(language)
  const fetch = vi.fn().mockResolvedValueOnce(reply({ ...absent, source: 'missing' }))
    .mockResolvedValueOnce(reply({ source: 'factory_default', vout_mv: 3300, auto_scan: false }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  await wrapper.get(id('startup-read')).trigger('click'); await flushPromises()
  expect(wrapper.get(id('startup-absent')).text()).toContain(absentText)
  expect(wrapper.get(id('startup-absent')).text()).not.toMatch(/\.py|script|factory|脚本|出厂/i)
  expect(wrapper.find(id('boot-result')).exists()).toBe(false)
  await wrapper.get(id('boot-read')).trigger('click'); await flushPromises()
  expect(wrapper.get(id('boot-result')).text()).toBe(`${source} · 3300 mV · ${scan}`)
  expect(wrapper.get<HTMLInputElement>(id('startup-voltage')).element.value).toBe('')
  expect(wrapper.get(id('startup-save')).attributes('disabled')).toBeDefined()
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('requires a new read and confirmation after another client replaces the saved configuration', async () => {
  const other = { source: 'new', vout_mv: 2800, auto_scan: true, revision: 'b'.repeat(64) }
  const next = { ...other, vout_mv: 3333 }
  const fetch = vi.fn().mockResolvedValueOnce(reply(saved))
    .mockResolvedValueOnce({ ...reply({ detail: 'Configuration changed since read' }, false), status: 409 })
    .mockResolvedValueOnce(reply(other)).mockResolvedValueOnce(reply(next))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  async function confirmVoltage(value: string) {
    await wrapper.get(id('startup-voltage')).setValue(value)
    await wrapper.get(id('startup-save')).trigger('click')
    await wrapper.get(id('confirmation-accept')).trigger('click')
    await flushPromises()
  }
  await wrapper.get(id('startup-read')).trigger('click')
  await flushPromises()
  await confirmVoltage('3333')
  expect(JSON.parse(fetch.mock.calls[1][1].body).expected_config).toEqual(saved)
  expect(wrapper.get('[role=alert]').text()).toContain('Configuration changed since read')
  expect(wrapper.get('[role=alert]').text()).toContain('review the current values')
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  expect(fetch).toHaveBeenCalledTimes(2)
  await wrapper.get(id('startup-read')).trigger('click')
  await flushPromises()
  expect((wrapper.get(id('startup-voltage')).element as HTMLInputElement).value).toBe('2800')
  expect(fetch).toHaveBeenCalledTimes(3)
  await confirmVoltage('3333')
  expect(JSON.parse(fetch.mock.calls[3][1].body)).toMatchObject({ expected_config: other, vout_mv: 3333, auto_scan: true })
  expect(wrapper.get('[role=status]').text()).toContain('next startup')
})

it('exposes boot history without JSON file operations for legacy record-only firmware', async () => {
  const fetch = vi.fn().mockResolvedValue(reply({ source: 'legacy_default', vout_mv: 3300, auto_scan: false }))
  vi.stubGlobal('fetch', fetch)
  const wrapper = await connected()
  await wrapper.setProps({ settings: { startup: false, startup_record: true, product: 'V3' } })
  expect(wrapper.find(id('startup-read')).exists()).toBe(false)
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  expect(fetch).not.toHaveBeenCalled()
  await wrapper.get(id('boot-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(id('boot-result')).text()).toContain('Used legacy defaults')
  expect(fetch.mock.calls.map(call => call[0])).toEqual(['/api/runtime/control/startup-config/boot-record'])
})

it.each([{ ...saved, revision: undefined }, { ...saved, revision: 'invalid' }, { ...absent, revision: undefined }])(
  'blocks editing when the JSON snapshot is missing its valid file revision', async record => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(record)))
    const wrapper = await connected()
    await wrapper.get(id('startup-read')).trigger('click')
    await flushPromises()
    expect(wrapper.find(id('startup-save')).exists()).toBe(false)
    expect(wrapper.get('[role=alert]').text()).toContain('Could not verify')
  },
)

it.each(['V4','HPMLink'])('saves only edited private startup fields for %s and accepts an independent screen edit', async product => {
  const initial = {source:'factory_default', revision:'private-v1:01070101050d5000', vout_mv:3333,
    auto_scan:true, auto_follow_vref:true, led_brightness_pct:80}
  const result = {...initial, source:'device_private', vout_mv:3300, auto_follow_vref:false, led_brightness_pct:30,
    revision:'private-v1:01010100e40c1e00'}
  const request = vi.fn().mockResolvedValueOnce(reply(initial)).mockResolvedValueOnce(reply(result))
    .mockResolvedValueOnce(reply({detail:'Startup field conflict (status 9)'}, false))
  vi.stubGlobal('fetch', request)
  const wrapper = mount(ProbeSettingsPanel, {props:{probeId:'usb-1', generation:8, stable:true, present:true, connected:true,
    busy:false, remote:false, settings:{startup:true,startup_storage:'private',product}}})
  await wrapper.get(id('startup-read')).trigger('click')
  await flushPromises()
  expect(wrapper.text()).not.toContain('MKLINK.CFG')
  expect(wrapper.text()).toContain('Factory startup settings')
  expect((wrapper.get(id('startup-voltage')).element as HTMLInputElement).value).toBe('3333')
  await wrapper.get(id('startup-vref')).setValue(false)
  await wrapper.get(id('startup-save')).trigger('click')
  await wrapper.get(id('confirmation-accept')).trigger('click')
  await flushPromises()
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({expected_probe_id:'usb-1',expected_config:initial,confirm_user:true,auto_follow_vref:false})
  expect((wrapper.get(id('startup-voltage')).element as HTMLInputElement).value).toBe('3300')
  await wrapper.get(id('startup-voltage')).setValue('5000')
  expect(wrapper.get(id('startup-save')).attributes('disabled')).toBeDefined()
  await wrapper.get(id('startup-high')).setValue(true)
  await wrapper.get(id('startup-save')).trigger('click')
  await wrapper.get(id('confirmation-accept')).trigger('click')
  await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('conflict')
  expect(wrapper.find(id('startup-save')).exists()).toBe(false)
  expect(request).toHaveBeenCalledTimes(3)
})

it('exposes the private boot record only when the probe advertises it', async () => {
  const request = vi.fn().mockResolvedValue(reply({source: 'new', vout_mv: 3333, auto_scan: true}))
  vi.stubGlobal('fetch', request)
  const settings = {startup: true, startup_storage: 'private', product: 'V4'}
  const wrapper = mount(ProbeSettingsPanel, {props: {
    probeId: 'usb-1', generation: 8, stable: true, present: true, connected: true,
    busy: false, remote: false, settings,
  }})
  expect(wrapper.find(id('boot-read')).exists()).toBe(false)
  await wrapper.setProps({settings: {...settings, startup_record: true}})
  await wrapper.get(id('boot-read')).trigger('click')
  await flushPromises()
  expect(wrapper.get(id('boot-result')).text()).toContain('Used startup settings saved on the probe')
  expect(wrapper.text()).not.toContain('MKLINK.CFG')
})

it('shows only supported private V3 fields and sends only the changed startup value', async () => {
  const initial = {source:'factory_default', revision:'private-v1:01070000e40c6400', vout_mv:3300,
    auto_scan:false, auto_follow_vref:false, led_brightness_pct:100}
  const request = vi.fn().mockResolvedValueOnce(reply(initial))
    .mockResolvedValueOnce(reply({...initial, source:'device_private', auto_scan:true, revision:'private-v1:01010100e40c6400'}))
  vi.stubGlobal('fetch', request)
  const wrapper = mount(ProbeSettingsPanel, {props:{probeId:'usb-1', generation:8, stable:true, present:true,
    connected:true, busy:false, remote:false, settings:{startup:true, startup_record:true, startup_storage:'private', product:'V3'}}})
  await wrapper.get(id('startup-read')).trigger('click')
  await flushPromises()
  expect(wrapper.find(id('startup-vref')).exists()).toBe(false)
  expect(wrapper.text()).toContain('Startup LED brightness')
  expect(wrapper.text()).not.toContain('backlight')
  expect(wrapper.text()).not.toContain('MKLINK.CFG')
  await wrapper.get(id('startup-scan')).setValue(true)
  await wrapper.get(id('startup-save')).trigger('click')
  await wrapper.get(id('confirmation-accept')).trigger('click')
  await flushPromises()
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({expected_probe_id:'usb-1',expected_config:initial,
    confirm_user:true,auto_scan:true})
  expect(wrapper.find(id('boot-read')).exists()).toBe(true)
})
