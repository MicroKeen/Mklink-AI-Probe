import { hpmFlashPreset } from '../lib/hpmFlashConfig'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { h, KeepAlive, ref, toRaw } from 'vue'
import OfflineFlashView from './OfflineFlashView.vue'
import DeviceConfigurationPanel from '../components/DeviceConfigurationPanel.vue'
import * as downloads from '../lib/downloadTextFile'
import router from '../router'
import { notifyPacksChanged, publishOnlineTarget } from '../lib/targetSelection'

enableAutoUnmount(afterEach)

const offlineMocks = vi.hoisted(() => ({
  getStatus: vi.fn(),
  inspectFlm: vi.fn().mockResolvedValue({flash_base: 0x08000000, flash_size: 524288}),
  packageCapability: vi.fn(),
  counterPackages: vi.fn(),
  readCounter: vi.fn(),
  listAlgorithms: vi.fn(),
  getSecurityStatus: vi.fn(),
  preview: vi.fn(),
  exportPackage: vi.fn(),
  deploy: vi.fn(),
  deploymentStatus: vi.fn(),
  trigger: vi.fn(),
}))

const onlineMocks = vi.hoisted(() => ({
  searchTargets: vi.fn(),
  inspectImage: vi.fn(),
  installPack: vi.fn(),
}))

const pickerMocks = vi.hoisted(() => ({ pickFlmFile: vi.fn() }))
vi.mock('../lib/filePicker', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/filePicker')>(),
  pickFlmFiles: async () => { const result = await pickerMocks.pickFlmFile(); return Array.isArray(result) ? result : result ? [result] : [] },
}))

vi.mock('../composables/useOfflineFlashApi', async importOriginal => ({
  ...await importOriginal<typeof import('../composables/useOfflineFlashApi')>(),
  useOfflineFlashApi: () => offlineMocks,
}))

vi.mock('../composables/useOnlineFlashApi', () => ({
  useOnlineFlashApi: () => onlineMocks,
}))

describe('OfflineFlashView', () => {
  it.each(['debug', 'hpm_rom_isp_uart'])('exports a V4 HPM image job offline using %s', async protocol => {
    offlineMocks.getStatus.mockResolvedValue({ available: false })
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin' }])
    const archive = new Blob(['ZIP'])
    offlineMocks.exportPackage.mockResolvedValue(archive)
    const save = vi.spyOn(downloads, 'saveBlobFile').mockResolvedValue(true)
    try {
      const wrapper = mount(OfflineFlashView)
      await flushPromises()
      expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V4')
      await wrapper.get('.target-result').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="offline-protocol"]').setValue(protocol)
      const input = wrapper.get('[data-testid="offline-firmware-input"]')
      Object.defineProperty(input.element, 'files', { value: [new File(['data'], 'sample.bin')] })
      await input.trigger('change')
      await flushPromises()
      await wrapper.get('[data-testid="offline-export"]').trigger('click')
      await flushPromises()
      expect(offlineMocks.exportPackage.mock.calls[0]?.[0]).toMatchObject({ task_format: 'hpm_v1', programming_protocol: protocol })
      expect(save).toHaveBeenCalledWith('sample.zip', archive, 'desktop')
      expect(offlineMocks.packageCapability).not.toHaveBeenCalled()
    } finally { save.mockRestore() }
  })
  it.each(['V3', 'V4'])('exports an unlimited serial job offline with no credential on %s', async model => {
    offlineMocks.getStatus.mockResolvedValue({ available: false })
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    const archive = new Blob(['ZIP'])
    offlineMocks.exportPackage.mockResolvedValue(archive)
    const save = vi.spyOn(downloads, 'saveBlobFile').mockResolvedValue(true)
    try {
      const wrapper = mount(OfflineFlashView)
      await flushPromises()
      await wrapper.get('[data-testid="offline-model"]').setValue(model)
      await wrapper.get('[data-testid="offline-add-flm"]').trigger('click')
      await flushPromises()
      const input = wrapper.get('[data-testid="offline-firmware-input"]')
      Object.defineProperty(input.element, 'files', { value: [new File(['hex'], 'sample.hex')] })
      await input.trigger('change')
      await wrapper.get('[data-testid="offline-count-track"]').setValue(false)
      await wrapper.get('[data-testid="offline-verify"]').setValue(false)
      await wrapper.get('[data-testid="offline-serial"]').setValue(true)
      const verify = wrapper.get<HTMLInputElement>('[data-testid="offline-verify"]')
      expect(verify.element.checked && verify.element.disabled).toBe(true)
      const button = wrapper.get('[data-testid="offline-export"]')
      expect(button.text()).toBe('下载到电脑')
      expect(wrapper.find('[data-testid="offline-deploy"]').exists()).toBe(false)
      expect(button.attributes('disabled')).toBeDefined()
      await wrapper.get('[data-testid="serial-address"]').setValue('0x080000FE')
      await wrapper.get('[data-testid="serial-encoding"]').setValue('ascii_decimal')
      await wrapper.get('[data-testid="serial-width"]').setValue('8')
      await wrapper.get('[data-testid="serial-start"]').setValue('1234')
      await wrapper.get('[data-testid="serial-step"]').setValue('7')
      expect(wrapper.find('[data-testid="offline-issuer-file"]').exists()).toBe(false)
      expect(button.attributes('disabled')).toBeUndefined()
      await button.trigger('click')
      await flushPromises()
      const [payload] = offlineMocks.exportPackage.mock.calls[0]
      expect(payload.serial_number).toEqual({address:'0x080000FE', encoding:'ascii_decimal', width:8, start:1234, step:7})
      expect(payload.max_success_count).toBeUndefined()
      expect(save).toHaveBeenCalledWith(model === 'V3' ? 'MKLINK.zip' : 'sample.zip', archive, 'desktop')
      await wrapper.get('[data-testid="serial-step"]').setValue(0)
      expect(button.attributes('disabled')).toBeDefined()
      expect(offlineMocks.deploy).not.toHaveBeenCalled()
    } finally { save.mockRestore() }
  })

  it.each(['V3','V4'])('shows one current credential on capable %s after selection, re-selection and cancel', async model => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model, probe_id: 'p',
      mkp_v1: true, counter_v1: true, option_feature_page1: 0xc00 })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-count-limit"]').setValue('10')
    const input = wrapper.get<HTMLInputElement>('[data-testid="offline-issuer-file"]')
    const status = wrapper.get('[data-testid="offline-issuer-status"]')
    const select = async (files: File[]) => {
      Object.defineProperty(input.element, 'files', { configurable: true, value: files })
      await input.trigger('change')
    }
    const file = new File([new Uint8Array(32)], 'bench.mkkey')
    expect(status.text()).toBe('未选凭据，本次不限次。')
    await select([file])
    expect(wrapper.find('[data-testid="offline-export"]').exists()).toBe(false)
    expect(status.text()).toContain('bench.mkkey')
    await select([])
    expect(status.text()).toContain('bench.mkkey')
    await select([file])
    expect(status.text()).toContain('bench.mkkey')
    await select([new File(['bad'], 'bad.mkkey')])
    expect(status.attributes('role')).toBe('alert')
    expect(wrapper.text()).toContain('32 字节')
    await select([file])
    expect(wrapper.text()).not.toContain('32 字节')
    expect(status.text()).toBe('bench.mkkey')
    await wrapper.get('button[aria-label="清除凭据选择"]').trigger('click')
    expect(status.text()).toBe('未选凭据，本次不限次。')
  })

  it.each([['debug', 0x4000], ['hpm_rom_isp_uart', 0x8000]] as const)(
    'enables HPM serial and bound quota for the advertised %s executor', async (protocol, capability) => {
      const caps = { available: true, model: 'V4', probe_id: 'p', hpm_v1: true, mkp_v1: true,
        counter_v1: true, option_feature_page1: 0xd68 | capability }
      offlineMocks.getStatus.mockResolvedValue(caps)
      offlineMocks.packageCapability.mockResolvedValue(caps)
      onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin' }])
      const wrapper = mount(OfflineFlashView)
      await flushPromises()
      await wrapper.get('.target-result').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="offline-protocol"]').setValue(protocol)
      await wrapper.get('[data-testid="offline-serial"]').setValue(true)
      expect(wrapper.find('[data-testid="serial-address"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="offline-deploy"]').text()).toBe('部署到下载器')
      await wrapper.get('[data-testid="offline-count-limit"]').setValue('3')
      expect(wrapper.find('[data-testid="offline-issuer-file"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="offline-export"]').exists()).toBe(false)
      await wrapper.get('[data-testid="offline-protocol"]').setValue(protocol === 'debug' ? 'hpm_rom_isp_uart' : 'debug')
      expect(wrapper.find('[data-testid="offline-issuer-file"]').exists()).toBe(false)
      wrapper.unmount()
    },
  )

  it('requests V3 extended capabilities when a positive limit is entered', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V3', probe_id:'p', mkp_v1:true, counter_v1:true })
    offlineMocks.packageCapability.mockResolvedValue({ probe_id:'p', mkp_v1:true, counter_v1:true, option_feature_page1:0xc00 })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-count-limit"]').setValue('3')
    await flushPromises()
    expect(offlineMocks.packageCapability.mock.calls.at(-1)?.at(-1)).toBe(true)
    expect(wrapper.find('[data-testid="offline-issuer-file"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="offline-job-folder"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="offline-export"]').exists()).toBe(false)
  })

  it('prepares a tracked V4 offline and validates the cumulative limit independently of the batch size', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: false })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    expect(wrapper.find('[data-testid="offline-format"]').exists()).toBe(false)
    const limit = wrapper.get('[data-testid="offline-count-limit"]')
    expect(limit.element).toHaveProperty('value', '0')
    await limit.setValue('1000000')
    expect(wrapper.text()).toContain('999999')
    await limit.setValue('17')
    expect(wrapper.find('[data-testid="offline-automatic-count"]').exists()).toBe(false)
    await wrapper.get('[data-testid="offline-count-track"]').setValue(false)
    expect(wrapper.get('[data-testid="offline-count-limit"]').attributes('disabled')).toBeDefined()
  })

  it('reads the selected MKP only on demand, distinguishing exhausted, pending and corrupt counters', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', probe_id: 'p', mkp_v1: true, counter_v1: true })
    const paths = ['/LineA/MKLINK.MKP','/LineB/MKLINK.MKP']
    offlineMocks.counterPackages.mockResolvedValue({ probe_id: 'p', paths })
    offlineMocks.readCounter.mockImplementation(async (id, path) => ({probe_id:id, path, state:path===paths[0]?0:4, used:1, maximum:1}))
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(offlineMocks.readCounter).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="offline-counter-refresh"]').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('已达上限')
    await wrapper.get('[data-testid="offline-counter-package"]').setValue(paths[1]); await flushPromises()
    expect(wrapper.text()).toContain('上次烧录未完成')
    offlineMocks.readCounter.mockResolvedValue({probe_id:'p',path:paths[1],state:3,used:0,maximum:1})
    await wrapper.get('[data-testid="offline-counter-refresh"]').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('损坏或不匹配')
    expect(wrapper.find('[data-testid="offline-counter-reading"]').exists()).toBe(false)
    expect(offlineMocks.deploy).not.toHaveBeenCalled()
  })

  it('names a V4 package after its first image and shows a single deployment action', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', probe_id: 'model-v4', mkp_v1: true, counter_v1: true })
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      await wrapper.get('[data-testid="offline-job-folder"]').setValue('Line A')
      const input = wrapper.get('[data-testid="offline-firmware-input"]')
      Object.defineProperty(input.element, 'files', { value: [
        new File(['one'], 'Demo.v1.BIN'), new File(['two'], 'App 2.hex'),
      ] })
      await input.trigger('change')
      expect(wrapper.get('.status-strip').text()).toContain('Line A/Demo.v1.MKP')
      await wrapper.get('button[title="下移"]').trigger('click')
      expect(wrapper.get('.status-strip').text()).toContain('Line A/App 2.MKP')
      expect(wrapper.get('.deploy-actions').findAll('button').map(button => button.text())).toEqual(['部署到下载器', '触发测试'])
      expect(wrapper.get('[data-testid="trigger-output"]').text()).toContain('等待触发测试')
      expect(wrapper.get('details.erase-disclosure').attributes('open')).toBeUndefined()
      expect(wrapper.get('details.erase-disclosure summary').text()).toContain('擦除与安全操作')
      expect(wrapper.text()).toContain('限制成功次数')
      expect(wrapper.text()).not.toContain('生成预览')
    } finally { wrapper.unmount() }
  })

  it('shows the untracked package choice when V4 firmware lacks the counter capability', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available:true, model:'V4', probe_id:'old', mkp_v1:true, counter_v1:false })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(wrapper.get('[data-testid="offline-count-track"]').element).toHaveProperty('checked',false)
    expect(wrapper.get('[data-testid="offline-count-track"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="offline-counter-refresh"]').exists()).toBe(false)
  })

  it('reports unsupported verification control and keeps verification unchecked after a confirmed rejection', async () => {
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    const reason = '该下载器不支持关闭烧录后校验'
    offlineMocks.deploy.mockRejectedValueOnce(Error(reason))
    offlineMocks.deploymentStatus.mockResolvedValueOnce({ state: 'failed', result: null, error: reason })
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      await wrapper.get('[data-testid="offline-model"]').setValue('V4')
      await wrapper.get('[data-testid="offline-add-flm"]').trigger('click')
      await flushPromises()
      const input = wrapper.get('[data-testid="offline-firmware-input"]')
      Object.defineProperty(input.element, 'files', { value: [new File(['hex'], 'firmware.hex')] })
      await input.trigger('change')
      await wrapper.get('[data-testid="offline-verify"]').setValue(false)
      await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain(reason)
      expect(wrapper.text()).not.toContain('升级')
      expect(wrapper.get<HTMLInputElement>('[data-testid="offline-verify"]').element.checked).toBe(false)
      expect(wrapper.find('[data-testid="deployment-query"]').exists()).toBe(false)
      expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
      expect(offlineMocks.trigger).not.toHaveBeenCalled()
    } finally { wrapper.unmount() }
  })
  it.each(['bin', 'hex'])('persists the default-on verification choice and uses it for %s preview/deployment', async format => {
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    let wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      expect(wrapper.get<HTMLInputElement>('[data-testid="offline-verify"]').element.checked).toBe(true)
      await wrapper.get('[data-testid="offline-model"]').setValue('V4')
      await wrapper.get('[data-testid="offline-add-flm"]').trigger('click')
      await flushPromises()
      const input = wrapper.get('[data-testid="offline-firmware-input"]')
      Object.defineProperty(input.element, 'files', { configurable: true, value: [new File(['data'], `firmware.${format}`)] })
      await input.trigger('change')
      await wrapper.get('[data-testid="offline-verify"]').setValue(false)
      expect(wrapper.text()).toContain('仍会检查 HEX 格式')
      await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
      await flushPromises()
      expect(offlineMocks.preview.mock.lastCall?.[0]).toMatchObject({ verify_after_download: false, reset_after_download: true })
      await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
      await flushPromises()
      expect(offlineMocks.deploy.mock.lastCall?.[0]).toMatchObject({ verify_after_download: false })
      await wrapper.get('[data-testid="offline-verify"]').setValue(true)
      expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
      await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
      await flushPromises()
      expect(offlineMocks.preview.mock.lastCall?.[0]).toMatchObject({ verify_after_download: true })
      await wrapper.get('[data-testid="offline-verify"]').setValue(false)
      wrapper.unmount()
      wrapper = mount(OfflineFlashView)
      await flushPromises()
      expect(wrapper.get<HTMLInputElement>('[data-testid="offline-verify"]').element.checked).toBe(false)
    } finally { wrapper.unmount() }
  })
  it('keeps a V3 automatic selection visible and blocked when an older probe appears', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: false })
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    const field = (id: string) => wrapper.get<HTMLInputElement>(`[data-testid="offline-${id}"]`)
    await field('model').setValue('V3')
    await field('add-flm').trigger('click')
    await flushPromises()
    const input = field('firmware-input')
    Object.defineProperty(input.element, 'files', { value: [new File(['hex'], 'sample.hex')] })
    await input.trigger('change')
    await field('automatic-count').setValue('5')
    await field('auto-program').setValue(true)
    expect(field('auto-help').text()).toContain('长按退出')
    expect(wrapper.find('[data-testid="offline-automatic-count"]').exists()).toBe(false)
    expect(field('export').element.disabled).toBe(false)
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V3', probe_id: 'p', mkp_v1: true,
      counter_v1: true, option_feature_page1: 0x73e07 })
    await field('refresh-probe').trigger('click')
    await flushPromises()
    expect(field('auto-warning').text()).toContain('升级固件')
    expect(field('auto-program').element.checked).toBe(true)
    expect(field('deploy').element.disabled).toBe(true)
    await field('auto-program').setValue(false)
    expect(field('auto-program').element.disabled).toBe(true)
    expect(field('automatic-count').element.value).toBe('5')
    expect(field('deploy').element.disabled).toBe(false)
    expect(offlineMocks.deploy).not.toHaveBeenCalled()
  })

  it.each([0, 4])('deploys a V3 automatic fixed-slot job with success limit %i and tests one board', async limit => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V3', probe_id: 'p', mkp_v1: true,
      counter_v1: true, option_feature_page1: 0x73e17 })
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    offlineMocks.deploy.mockResolvedValue({ model:'V3', task_format:'mkp_v1', script_name:'MKLINK.MKP',
      status:'deployed', max_success_count:limit, used:0, package_crc:0x12345678 })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    const field = (id: string) => wrapper.get<HTMLInputElement>(`[data-testid="offline-${id}"]`)
    await field('add-flm').trigger('click')
    await flushPromises()
    const input = field('firmware-input')
    Object.defineProperty(input.element, 'files', { value: [new File(['hex'], 'sample.hex')] })
    await input.trigger('change')
    await field('automatic-count').setValue('3')
    await field('auto-program').setValue(true)
    expect(wrapper.find('[data-testid="offline-job-folder"]').exists()).toBe(false)
    const key = new File([new Uint8Array(32)], 'bench.mkkey')
    if (limit) {
      await field('count-limit').setValue(String(limit))
      const file = field('issuer-file')
      Object.defineProperty(file.element, 'files', { value: [key] })
      await file.trigger('change')
      const panel = wrapper.getComponent({ name: 'WorkVolumePanel' })
      panel.vm.$emit('blocked', true)
      await flushPromises()
      expect(field('deploy').element.disabled).toBe(true)
      panel.vm.$emit('blocked', false)
      await flushPromises()
    }
    expect(field('deploy').element.disabled).toBe(false)
    await field('deploy').trigger('click')
    await flushPromises()
    const call = offlineMocks.deploy.mock.lastCall!
    expect(call[0]).toMatchObject({ model:'V3', task_format:'mkp_v1', auto_download_count:1,
      automatic_programming:true, max_success_count:limit })
    expect(call[0].package_directory).toBeUndefined()
    if (limit) expect(toRaw(call[5])).toBe(key)
    expect(offlineMocks.trigger).not.toHaveBeenCalled()
    expect(field('trigger').text()).toBe('测试一板')
    await field('trigger').trigger('click')
    await flushPromises()
    expect(offlineMocks.trigger).toHaveBeenCalledTimes(1)
    expect(offlineMocks.trigger.mock.lastCall?.slice(0,2)).toEqual(['V3','MKLINK.MKP'])
    expect(offlineMocks.trigger.mock.lastCall?.slice(-2)).toEqual([0x12345678,'mkp_v1'])
    await field('auto-program').setValue(false)
    expect(field('trigger').element.disabled).toBe(true)
    expect(field('automatic-count').element.value).toBe('3')
  })

  it('keeps the finite replacement settings for V3', async () => {
    const part = 'STM32F103RE'
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: part, vendor: part.startsWith('HPM') ? 'HPMicro' : 'STMicroelectronics', installed: true, source: 'builtin' }])
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      await wrapper.get('[data-testid="offline-model"]').setValue('V3')
      await wrapper.get('.target-result').trigger('click')
      await flushPromises()
      const count = wrapper.get('[data-testid="offline-automatic-count"]')
      expect((count.element as HTMLInputElement).value).toBe('1')
      expect(wrapper.find('[data-testid="offline-connection-timeout"]').exists()).toBe(false)
      await count.setValue('3')
      await wrapper.get('[data-testid="offline-connection-timeout"]').setValue('15000')
      await count.setValue('1')
      expect(wrapper.find('[data-testid="offline-connection-timeout"]').exists()).toBe(false)
      await count.setValue('2')
      expect(wrapper.get<HTMLInputElement>('[data-testid="offline-connection-timeout"]').element.value).toBe('15000')
    } finally { wrapper.unmount() }
  })
  it('deploys ARM reset modes and confirms the selected power-cycle voltage before triggering', async () => {
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    const wrapper = mount(OfflineFlashView, { global: { stubs: { teleport: true } } })
    try {
      await flushPromises()
      await wrapper.get('[data-testid="offline-model"]').setValue('V4')
      await wrapper.get('[data-testid="offline-add-flm"]').trigger('click')
      await flushPromises()
      const input = wrapper.get('[data-testid="offline-firmware-input"]')
      Object.defineProperty(input.element, 'files', { configurable: true, value: [new File(['hex'], 'firmware.hex')] })
      await input.trigger('change')
      expect(wrapper.find('[data-testid="offline-connection-timeout"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="offline-automatic-count"]').exists()).toBe(false)
      const reset = wrapper.get('[data-testid="offline-reset-mode"]')
      expect(reset.findAll('option').map(option => option.attributes('value'))).toEqual(['software', 'hardware', 'power_cycle'])
      for (const mode of ['software', 'hardware', 'power_cycle']) {
        await reset.setValue(mode)
        expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
        if (mode === 'power_cycle') await wrapper.get('[data-testid="offline-reset-voltage"]').setValue('1800')
        await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
        await flushPromises()
        expect(offlineMocks.deploy.mock.lastCall?.[0]).toMatchObject({
          reset_after_download: true, reset_mode: mode, reset_voltage_mv: mode === 'power_cycle' ? 1800 : null,
        })
      }
      await wrapper.get('[data-testid="offline-trigger"]').trigger('click')
      expect(wrapper.get('[role="alertdialog"]').text()).toContain('恢复 1.8V')
      expect(offlineMocks.trigger).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="confirmation-cancel"]').trigger('click')
      await flushPromises()
      expect(offlineMocks.trigger).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="offline-trigger"]').trigger('click')
      await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
      await flushPromises()
      expect(offlineMocks.trigger).toHaveBeenCalledOnce()
      await wrapper.get('[data-testid="offline-reset-voltage"]').setValue('3300')
      expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    } finally { wrapper.unmount() }
  })
  it('keeps chip input enabled and focused while suggestions are in flight', async () => {
    vi.useFakeTimers()
    const wrapper = mount(OfflineFlashView, { attachTo: document.body })
    try {
      await flushPromises()
      let finish!: (value: unknown[]) => void
      onlineMocks.searchTargets.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      const input = wrapper.get<HTMLInputElement>('[data-testid="offline-target-search"]')
      input.element.focus()
      await input.setValue('H')
      await vi.advanceTimersByTimeAsync(151)
      expect(input.element.matches(':disabled')).toBe(false)
      expect(document.activeElement).toBe(input.element)
      await input.setValue('HPM5301')
      finish([{ part_number: 'HPM5300', vendor: 'HPMicro' }])
      await flushPromises()
      expect(input.element.value).toBe('HPM5301')
      expect(document.activeElement).toBe(input.element)
      expect(wrapper.find('[data-testid="offline-probe"]').exists()).toBe(false)
    } finally { wrapper.unmount(); vi.useRealTimers() }
  })
  it('shares one chip, probe model and protocol between image and option-byte tabs', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'STM32F103RC', vendor: 'ST', installed: true }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const sidebar = wrapper.get('[data-testid="offline-shared-device"]')
    expect(sidebar.text()).toContain('STM32F103RC')
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click')
    await flushPromises()
    expect(sidebar.isVisible()).toBe(true)
    expect(wrapper.findAll('[data-testid="offline-model"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-testid="offline-target-search"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-testid="offline-protocol"]')).toHaveLength(1)
    expect(wrapper.getComponent(DeviceConfigurationPanel).props()).toMatchObject({ model: 'V4', partNumber: 'STM32F103RC' })
    wrapper.getComponent(DeviceConfigurationPanel).vm.$emit('update:changes', { DATA0: '0x5A' })
    expect(wrapper.get('[data-testid="offline-deploy"]').isVisible()).toBe(true)
    expect(wrapper.get('[data-testid="offline-unlock"]').element.closest('#offline-image-panel')).toBeNull()
    expect(wrapper.get('.production-panel').attributes('style') || '').not.toContain('display: none')
    await wrapper.get('[data-testid="offline-image-tab"]').trigger('click')
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click')
    await flushPromises()
    expect(wrapper.getComponent(DeviceConfigurationPanel).props('changes')).toEqual({ DATA0: '0x5A' })
    wrapper.unmount()
  })
  it('deploys image and confirmed UART OTP together without direct programming', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin' }])
    offlineMocks.getStatus.mockResolvedValue({ available: true, disk_path: 'G:/' })
    const wrapper = mount(OfflineFlashView, { global: { stubs: { teleport: true } } })
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, json: async () => ({ part_number: 'HPM5301', chip_id: 0x11705142,
      capability: 'profile_v1', rom_version: 1, soc_revision: 2, hard_lock: 0, source: 'rom_otp', read_at: 'now', words: [{ word: 69, current: 5, shadow: null, locked: null }] }) } as Response)
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click'); await flushPromises()
    await wrapper.get('[data-testid="isp-otp-write-view"]').trigger('click')
    await wrapper.get('[data-testid="isp-otp-add"]').trigger('click')
    await wrapper.get('[aria-label="OTP word values"]').setValue('00000007')
    await wrapper.get('form').trigger('submit')
    const input = wrapper.get('[data-testid="offline-firmware-input"]')
    Object.defineProperty(input.element, 'files', { configurable: true, value: [new File(['bin'], 'firmware.bin')] })
    await input.trigger('change')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="isp-otp-deploy-confirm"]').setValue(true)
    await wrapper.get('[data-testid="offline-image-tab"]').trigger('click')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click'); await flushPromises()
    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    const payload = offlineMocks.deploy.mock.calls[0][0]
    expect(payload.firmwares).toHaveLength(1)
    expect(payload.hpm_isp_otp).toEqual({ target_identity: { chip_id: 0x11705142, rom_version: 1, soc_revision: 2 },
      words: [{ word: 69, expected: 5, desired: 7 }], confirm_irreversible: true })
    expect(wrapper.find('[data-testid="isp-otp-program"]').exists()).toBe(false)
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/hpm-isp-otp/batch-program'))).toHaveLength(0)
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/device/connect'))).toBe(false)
    wrapper.unmount()
  })
  it('deploys a confirmed JTAG OTP recipe with images and blocks unconfirmed edits', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin' }])
    offlineMocks.getStatus.mockResolvedValue({ available: true, disk_path: 'G:/' })
    const wrapper = mount(OfflineFlashView, { global: { stubs: { teleport: true } } })
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click'); await flushPromises()
    expect(wrapper.text()).not.toContain('HPM 板卡')
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click')
    await wrapper.get('[data-testid="offline-otp-write-view"]').trigger('click')
    await wrapper.get('[data-testid="offline-otp-add"]').trigger('click')
    await wrapper.get('[aria-label="OTP word values"]').setValue('00000007')
    await wrapper.get('[data-testid="offline-otp-add-confirm"]').trigger('submit')
    await wrapper.get('[aria-label="OTP expected 69"]').setValue('0x00000005')
    const input = wrapper.get('[data-testid="offline-firmware-input"]')
    Object.defineProperty(input.element, 'files', { configurable: true, value: [new File(['bin'], 'firmware.bin')] })
    await input.trigger('change')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="offline-otp-confirm"]').setValue(true)
    await wrapper.get('[data-testid="offline-image-tab"]').trigger('click')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click'); await flushPromises()
    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    const payload = offlineMocks.deploy.mock.calls[0][0]
    expect(payload.board).toBe('hpm5301evklite')
    expect(payload.hpm_flash_cfg).toEqual(['0xfcf90002U', '0x00000005U', '0x00001000U', '0xf3000000U'])
    expect(payload.firmwares).toHaveLength(1)
    expect(payload.hpm_user_otp).toEqual({ words: [{ word: 69, expected: '0x00000005', desired: '0x00000007' }],
      locks: [], expected_hard_lock: '', confirm_irreversible: true })
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('program'))).toBe(false)
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click')
    await wrapper.get('[aria-label="OTP expected 69"]').setValue('0x00000001')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
  it('reads UART OTP without a BIN or SD, and discards stale data after a protocol change', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301xEGx', vendor: 'HPMicro', installed: true, source: 'builtin' }])
    offlineMocks.getStatus.mockResolvedValue({ available: false })
    const wrapper = mount(OfflineFlashView, { global: { stubs: { teleport: true } } })
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
    const snapshot = { part_number: 'HPM5301XEGX', chip_id: 0x11705142, hard_lock: 0, read_at: 'now', source: 'rom',
      words: [{ word: 69, current: 123, shadow: null, locked: null }] }
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, json: async () => snapshot } as Response)
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click')
    await flushPromises()
    const [url, init] = vi.mocked(fetch).mock.lastCall!
    expect(String(url)).toContain('/hpm-isp-otp/read')
    expect(JSON.parse(init!.body as string)).toEqual({ part_number: 'HPM5301XEGX', model: 'V4', extended: true })
    expect(wrapper.get('[data-testid="hpm-isp-otp"]').text()).toContain('0x0000007B')
    expect(wrapper.get('[data-testid="offline-export"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="hpm-isp-otp"]').find('dialog').exists()).toBe(false)
    let finish!: (value: Response) => void
    vi.mocked(fetch).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    await wrapper.get('[data-testid="isp-otp-read"]').trigger('click')
    expect(wrapper.get('[data-testid="hpm-isp-otp"]').text()).not.toContain('0x0000007B')
    expect(wrapper.get('[data-testid="isp-otp-read"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="offline-protocol"]').setValue('debug')
    finish({ ok: true, json: async () => snapshot } as Response)
    await flushPromises()
    await wrapper.get('[data-testid="offline-image-tab"]').trigger('click')
    await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
    expect(wrapper.get('[data-testid="offline-image-tab"]').attributes('aria-selected')).toBe('true')
    expect(wrapper.get('#offline-configuration-panel').attributes('style')).toContain('display: none')
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/device/connect'))).toBe(false)
    wrapper.unmount()
  })
  it('adopts online chip defaults and refreshes imported targets without a device connection', async () => {
    onlineMocks.searchTargets.mockImplementation(async (part: string) => [{ part_number: part, installed: true, vendor: 'Fixture' }])
    publishOnlineTarget('STM32F103RC')
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(wrapper.text()).toContain('STM32F103RC')
    expect(offlineMocks.listAlgorithms).toHaveBeenCalledWith('STM32F103RC')
    publishOnlineTarget('STM32F407VG'); await flushPromises()
    expect(offlineMocks.listAlgorithms).toHaveBeenCalledWith('STM32F407VG')
    onlineMocks.searchTargets.mockClear()
    notifyPacksChanged(); await flushPromises()
    expect(onlineMocks.searchTargets).toHaveBeenCalledWith('STM32F407VG', { limit: 30 })
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/device/connect'))).toBe(false)
    wrapper.unmount()
  })
  beforeEach(() => {
    vi.clearAllMocks()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      kind: 'option_bytes', read_supported: false, fields: [], reason: 'Configuration description fixture',
    }) }))
    const stored = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => { stored.set(key, value) },
      removeItem: (key: string) => { stored.delete(key) },
      clear: () => { stored.clear() },
    })
    offlineMocks.getStatus.mockResolvedValue({
      available: true,
      disk_path: 'TEST_DISK',
      python_dir: 'TEST_DISK/python',
      flm_dir: 'TEST_DISK/FLM',
    })
    offlineMocks.listAlgorithms.mockResolvedValue([])
    offlineMocks.getSecurityStatus.mockResolvedValue({
      model: 'V3', part_number: '', supported: false,
      unlock_supported: false, lock_supported: false, family: '',
      reason: '该器件尚未通过脱机加锁/解锁真机验证',
      unlock_erases_flash: false, reversible_lock: false,
      voltage_options_mv: [], default_voltage_mv: null,
    })
    onlineMocks.searchTargets.mockResolvedValue([])
    onlineMocks.installPack.mockResolvedValue({ result: { status: 'installed' }, events: [] })
    offlineMocks.deploy.mockResolvedValue({
      status: 'deployed',
      model: 'V4',
      script_name: 'factory-download.py',
      files: ['python/factory-download.py', 'firmware.hex'],
    })
    offlineMocks.preview.mockResolvedValue({
      model: 'V4',
      script_name: 'factory-download.py',
      script: '# generated preview',
    })
    offlineMocks.trigger.mockResolvedValue({ status: 'completed', lines: ['offline download finished'] })
    vi.stubGlobal('confirm', vi.fn(() => true))
  })

  it('offers CTRL-AP recovery without a voltage control or post-download lock', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'nRF54L15', vendor: 'Nordic', pack_id: '',
      pack_version: '', installed: true, source: 'builtin',
    }])
    offlineMocks.getSecurityStatus.mockResolvedValue({
      model: 'V4', part_number: 'nRF54L15', supported: true,
      unlock_supported: true, lock_supported: false, family: 'nrf54l15-ctrl-ap', reason: '',
      unlock_erases_flash: true, reversible_lock: false,
      voltage_options_mv: [], default_voltage_mv: null, apply_method: 'ctrl-ap',
    })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="offline-security-voltage"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="offline-lock"]').attributes('disabled')).toBeDefined()
    const unlock = wrapper.get<HTMLInputElement>('[data-testid="offline-unlock"]')
    await unlock.setValue(true)
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('UICR')
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('不会切换目标供电电压')
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(unlock.element.checked).toBe(true)
  })

  it('registers a top-level offline flash route', () => {
    const route = router.getRoutes().find(candidate => candidate.name === 'offline-flash')
    expect(route?.path).toBe('/offline-flash')
  })

  it('prepares a native V3 task offline without exposing a format picker', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: false })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    expect(wrapper.text()).toContain('MKLINK.MKP')
    expect(wrapper.text()).not.toContain('脱机任务格式')
    expect(wrapper.find('[data-testid="offline-export"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="offline-beep-duration"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="offline-program-settings"]').find('[data-testid="offline-count-limit"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="offline-export"]').attributes('disabled')).toBeDefined()
  })

  it.each(['V2', 'V3', 'V4'])('detects %s from the connected probe instead of a saved model', async model => {
    localStorage.setItem('mklink.offlineFlash.settings', JSON.stringify({ model: 'V3' }))
    offlineMocks.getStatus.mockResolvedValue({ available: true, probe_id: 'probe-a', model, version: `${model}.9.1` })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', model)
    expect(wrapper.get('[data-testid="offline-model"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="offline-detected-model"]').text()).toContain(`${model}.9.1`)
    expect(offlineMocks.deploy).not.toHaveBeenCalled()
    expect(offlineMocks.trigger).not.toHaveBeenCalled()
    expect(vi.mocked(fetch).mock.calls.some(([url]) => /runtime\/select|device\/connect/.test(String(url)))).toBe(false)
  })

  it.each([['V3', false], ['V3', true], ['V4', false], ['V4', true]] as const)(
    'explicitly checks the selected %s without a target, capability %s', async (model, supported) => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, probe_id: 'probe-a', model, mkp_v1: null })
    offlineMocks.packageCapability.mockResolvedValue({ probe_id: 'probe-a', mkp_v1: supported })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(wrapper.text()).not.toContain('脱机任务格式')
    expect(offlineMocks.packageCapability).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="offline-refresh-probe"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.packageCapability).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="offline-script-name"]').exists()).toBe(!supported)
    if (model === 'V3') expect(offlineMocks.packageCapability.mock.calls[0]?.at(-1)).toBe(true)
    if (model === 'V3') expect(wrapper.text().includes('offline_download.py')).toBe(!supported)
    expect(wrapper.find('[data-testid="offline-export"]').exists()).toBe(false)
    expect(offlineMocks.trigger).not.toHaveBeenCalled()
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/device/connect'))).toBe(false)
  })

  it('keeps a confirmed native format on the same probe and forgets it after the volume is lost', async () => {
    const probe = { available: true, probe_id: 'a', model: 'V3', version: 'V3.7.3' }
    offlineMocks.getStatus.mockResolvedValue({ ...probe, mkp_v1: true, option_feature_page1: 0 })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    const refresh = async () => { await wrapper.get('[data-testid="offline-refresh-probe"]').trigger('click'); await flushPromises() }
    expect(wrapper.find('option[value="script"]').exists()).toBe(false)
    offlineMocks.getStatus.mockResolvedValue({ ...probe, mkp_v1: null })
    await refresh()
    expect(wrapper.find('option[value="script"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('MKLINK.MKP')
    expect(offlineMocks.packageCapability).not.toHaveBeenCalled()
    offlineMocks.getStatus.mockRejectedValueOnce(Error('Volume unavailable'))
    await refresh()
    await refresh()
    expect(offlineMocks.packageCapability).toHaveBeenCalledTimes(1)
  })

  it('ignores a delayed capability response after probing different firmware under the same USB ID', async () => {
    const probe = { available: true, probe_id: 'a', model: 'V3', version: 'first', mkp_v1: null }
    offlineMocks.getStatus.mockResolvedValue(probe)
    let finish!: (value: { probe_id: string; mkp_v1: boolean }) => void
    offlineMocks.packageCapability.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-refresh-probe"]').trigger('click'); await flushPromises()
    offlineMocks.packageCapability.mockResolvedValueOnce({ probe_id: 'a', mkp_v1: true })
    offlineMocks.getStatus.mockResolvedValue({ ...probe, version: 'replacement' })
    await wrapper.get('[data-testid="offline-refresh-probe"]').trigger('click'); await flushPromises()
    finish({ probe_id: 'a', mkp_v1: false }); await flushPromises()
    expect(wrapper.text()).toContain('MKLINK.MKP')
  })

  it('drops live probe capabilities and retains the selected model for host export after unplugging', async () => {
    vi.useFakeTimers()
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      offlineMocks.getStatus.mockResolvedValue({ available: false, probes: [{ probe_id: 'a' }, { probe_id: 'b' }] })
      await vi.advanceTimersByTimeAsync(3000)
      await flushPromises()
      expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
      expect(wrapper.find('[data-testid="offline-export"]').exists()).toBe(false)
      offlineMocks.getStatus.mockResolvedValue({ available: true, probe_id: 'probe-a', model: 'V4', version: 'V4.7.1' })
      await vi.advanceTimersByTimeAsync(3000)
      await flushPromises()
      expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V4')
      offlineMocks.getStatus.mockResolvedValue({ available: false, probes: [] })
      await vi.advanceTimersByTimeAsync(3000)
      await flushPromises()
      expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V4')
      expect(wrapper.get('[data-testid="offline-model"]').attributes('disabled')).toBeUndefined()
      expect(wrapper.find('[data-testid="offline-detected-model"]').exists()).toBe(false)
      expect(wrapper.get('[data-testid="offline-export"]').text()).toBe('下载到电脑')
      expect(wrapper.find('[data-testid="offline-deploy"]').exists()).toBe(false)
      wrapper.unmount()
      const calls = offlineMocks.getStatus.mock.calls.length
      await vi.advanceTimersByTimeAsync(9000)
      expect(offlineMocks.getStatus).toHaveBeenCalledTimes(calls)
    } finally { wrapper.unmount(); vi.useRealTimers() }
  })

  it('discards a poll for the previous probe when the user selects another device', async () => {
    vi.useFakeTimers()
    const probes = [{ probe_id: 'a', port: 'COM1' }, { probe_id: 'b', port: 'COM2' }]
    const first = { available: true, probes, probe_id: 'a', model: 'V4', version: 'V4.7.4' }
    offlineMocks.getStatus.mockResolvedValue(first)
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      let finish!: (value: unknown) => void
      offlineMocks.getStatus.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      await vi.advanceTimersByTimeAsync(3000)
      await wrapper.get('[data-testid="offline-probe"]').setValue('b')
      offlineMocks.getStatus.mockResolvedValue({ ...first, probe_id: 'b', model: 'V3', version: 'V3.7.0' })
      finish({ ...first, probes: [probes[0]] })
      await flushPromises()
      expect(offlineMocks.getStatus).toHaveBeenLastCalledWith('b', true)
      expect(wrapper.get<HTMLSelectElement>('[data-testid="offline-probe"]').element.value).toBe('b')
      expect(wrapper.text()).toContain('V3.7.0')
    } finally { wrapper.unmount(); vi.useRealTimers() }
  })
  it('polls quietly without overlapping requests and honors an explicit refresh queued during polling', async () => {
    vi.useFakeTimers()
    const status = { available: true, probe_id: 'probe-a', model: 'V4', version: 'V4.7.4' }
    offlineMocks.getStatus.mockResolvedValue(status)
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      let finish!: (value: typeof status) => void
      offlineMocks.getStatus.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      await vi.advanceTimersByTimeAsync(3000)
      expect(offlineMocks.getStatus).toHaveBeenCalledTimes(2)
      const button = wrapper.get('[data-testid="offline-refresh-probe"]')
      expect(button.text()).toBe('刷新下载器')
      expect(button.attributes('disabled')).toBeUndefined()
      expect(wrapper.get('[data-testid="offline-detected-model"]').text()).toContain('V4.7.4')
      await vi.advanceTimersByTimeAsync(9000)
      expect(offlineMocks.getStatus).toHaveBeenCalledTimes(2)
      await button.trigger('click')
      expect(button.text()).toBe('识别中…')
      expect(offlineMocks.getStatus).toHaveBeenCalledTimes(2)
      finish(status)
      await flushPromises()
      expect(offlineMocks.getStatus).toHaveBeenCalledTimes(3)
      expect(offlineMocks.getStatus).toHaveBeenLastCalledWith('', true)
      expect(button.text()).toBe('刷新下载器')
      expect(offlineMocks.deploy).not.toHaveBeenCalled()
      expect(offlineMocks.trigger).not.toHaveBeenCalled()
    } finally { wrapper.unmount(); vi.useRealTimers() }
  })

  it('requires an explicit choice among multiple probes and reads only that choice', async () => {
    const probes = [{ probe_id: 'a', port: 'COM1', alias: 'Bench A' }, { probe_id: 'b', port: 'COM2', alias: 'Bench B' }]
    offlineMocks.getStatus.mockImplementation(async probe => probe === 'b'
      ? { available: true, probes, probe_id: 'b', model: 'V2', version: 'V2.9.2' }
      : { available: false, probes })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', '')
    await wrapper.get('[data-testid="offline-probe"]').setValue('b')
    await flushPromises()
    expect(offlineMocks.getStatus).toHaveBeenLastCalledWith('b', true)
    expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V2')
    expect(wrapper.get<HTMLInputElement>('[data-testid="offline-script-name"]').element.value).toBe('offline_download.py')
  })

  it('re-detects a unique replacement when the explicitly selected probe disappears', async () => {
    const probes = [{ probe_id: 'a', port: 'COM1' }, { probe_id: 'b', port: 'COM2' }]
    offlineMocks.getStatus.mockResolvedValue({ available: false, probes })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    offlineMocks.getStatus.mockResolvedValue({ available: true, probes, probe_id: 'b', model: 'V2' })
    await wrapper.get('[data-testid="offline-probe"]').setValue('b')
    await flushPromises()
    const replacement = [{ probe_id: 'a', port: 'COM1' }]
    offlineMocks.getStatus.mockResolvedValueOnce({ available: false, probes: replacement })
      .mockResolvedValueOnce({ available: true, probes: replacement, probe_id: 'a', model: 'V4' })
    await wrapper.get('[data-testid="offline-refresh-probe"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.getStatus).toHaveBeenLastCalledWith()
    expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V4')
    expect(wrapper.find('[data-testid="offline-probe"]').exists()).toBe(false)
  })

  it('discards stale discovery after navigation and resumes only one polling loop', async () => {
    vi.useFakeTimers()
    let finish!: (value: unknown) => void
    offlineMocks.getStatus.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const active = ref(true)
    const wrapper = mount({ render: () => h(KeepAlive, null, { default: () => active.value ? h(OfflineFlashView) : h('div') }) })
    try {
      await flushPromises()
      active.value = false
      await flushPromises()
      active.value = true
      await flushPromises()
      finish({ available: true, model: 'V2', version: 'V2.9.2' })
      await flushPromises()
      expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', '')
      offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', version: 'V4.7.1' })
      await vi.advanceTimersByTimeAsync(3000)
      await flushPromises()
      expect(offlineMocks.getStatus).toHaveBeenCalledTimes(2)
      expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V4')
    } finally { wrapper.unmount(); vi.useRealTimers() }
  })

  it('recovers discovery after a temporary error without leaving a blocking alert', async () => {
    offlineMocks.getStatus.mockRejectedValueOnce(Error('USB temporarily unavailable'))
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    expect(wrapper.get('[data-testid="offline-probe-reason"]').text()).toContain('USB temporarily unavailable')
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', version: 'V4.7.1' })
    await wrapper.get('[data-testid="offline-refresh-probe"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="offline-probe-reason"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="offline-error"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="offline-model"]').element).toHaveProperty('value', 'V4')
  })

  it('keeps high clocks available when switching from V3 to updated V2', async () => {
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    const clock = wrapper.get('[data-testid="offline-clock"]')
    expect(clock.find('option[value="20000000"]').exists()).toBe(true)
    expect(clock.find('option[value="30000000"]').exists()).toBe(true)
    await clock.setValue('30000000')
    await wrapper.get('[data-testid="offline-model"]').setValue('V2')
    expect(clock.element).toHaveProperty('value', '30000000')
    expect(clock.find('option[value="20000000"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('高速时序')
    wrapper.unmount()
  })

  it('offers the complete offline clock catalog and excludes 8 MHz for HPM JTAG', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin' }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const clock = wrapper.get('[data-testid="offline-clock"]')
    const values = clock.findAll('option:not([disabled])').map(option => Number(option.attributes('value')))
    expect(values).toEqual([1000, 5000, 10000, 20000, 50000, 100000, 200000, 500000,
      1000000, 2000000, 4000000, 5000000, 10000000, 20000000, 30000000])
    await clock.setValue('5000')
    expect(clock.element).toHaveProperty('value', '5000')
    expect(wrapper.text()).toContain('JTAG')
  })

  it('provides multi-file firmware selection and an editable BIN address', () => {
    const source = readFileSync('src/views/OfflineFlashView.vue', 'utf8')

    expect(source).toContain('multiple accept=".bin,.hex,.elf,.axf"')
    expect(source).toContain('v-model="item.base_address"')
    expect(source).toContain('自动烧录次数')
    expect(source).toContain('data-testid="offline-clock"')
    expect(source).toContain('添加本地 FLM')
    expect(source).toContain('offline-shared-device')
  })

  it('previews and deploys option-only changes without firmware, then clears them on model change', async () => {
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await flushPromises()
    await wrapper.get('[data-testid="offline-configuration-tab"]').trigger('click')
    await flushPromises()
    wrapper.getComponent(DeviceConfigurationPanel).vm.$emit('update:changes', { DATA0: '0x5A' })
    await wrapper.get('[data-testid="offline-image-tab"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.preview.mock.calls[0]?.[0]).toMatchObject({ option_bytes: { DATA0: '0x5A' }, firmwares: [], algorithms: [] })
    expect(offlineMocks.deploy).toHaveBeenCalledTimes(1)
    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    await flushPromises()
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it.each(['desktop', 'usb', 'browser'])('deploys with a manually selected %s FLM source', async kind => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, disk_path: 'G:\\', python_dir: 'G:\\python', flm_dir: 'G:\\FLM' })
    const source = kind === 'browser' ? new File(['algorithm'], 'Device.FLM')
      : kind === 'usb' ? 'G:\\FLM\\Device.FLM' : 'C:\\Users\\test\\Desktop\\Device.FLM'
    pickerMocks.pickFlmFile.mockResolvedValue(source)
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      await wrapper.get('[data-testid="offline-model"]').setValue('V4')
      await wrapper.get('[data-testid="offline-add-flm"]').trigger('click')
      await flushPromises()
      const input = wrapper.get('input[type="file"][multiple]')
      Object.defineProperty(input.element, 'files', { configurable: true, value: [new File(['hex'], 'firmware.hex')] })
      await input.trigger('change')
      expect(wrapper.find('[data-testid="offline-selection-warning"]').exists()).toBe(false)
      const deployButton = wrapper.get('[data-testid="offline-deploy"]')
      expect(deployButton.attributes('disabled')).toBeUndefined()
      await deployButton.trigger('click')
      await flushPromises()
      expect(offlineMocks.preview).toHaveBeenCalledOnce()
      const [payload] = offlineMocks.preview.mock.calls[0]
      expect(payload.algorithms).toEqual([expect.objectContaining({
        source_kind: 'upload', file_name: 'Device.FLM',
        source_path: kind === 'browser' ? null : source,
        upload_index: kind === 'browser' ? 0 : null,
      })])
      expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    } finally { wrapper.unmount() }
  })

  it.each([
    ['deploy', 'offline file operation failed: Device.FLM: file is in use', 'U 盘文件更新失败'],
    ['trigger', 'Unable to connect to MKLink CDC port', '无法连接下载器命令串口'],
    ['trigger', 'Unexpected device response', 'Unexpected device response'],
    ['trigger', 'Multiplex target status 5 (opcode 0x1C); record=0x2, detail=7, address=0x08000000', '未报告具体失败步骤'],
  ])('shows actionable details for %s errors: %s', async (operation, detail, expected) => {
    pickerMocks.pickFlmFile.mockResolvedValue(new File(['algorithm'], 'Device.FLM'))
    if (operation === 'deploy') offlineMocks.deploy.mockRejectedValueOnce(new Error(detail))
    else offlineMocks.trigger.mockRejectedValueOnce(new Error(detail))
    const wrapper = mount(OfflineFlashView)
    try {
      await flushPromises()
      await wrapper.get('[data-testid="offline-model"]').setValue('V4')
      await wrapper.get('[data-testid="offline-add-flm"]').trigger('click')
      await flushPromises()
      const input = wrapper.get('input[type="file"][multiple]')
      Object.defineProperty(input.element, 'files', { value: [new File(['hex'], 'firmware.hex')] })
      await input.trigger('change')
      await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
      await flushPromises()
      if (operation === 'trigger') {
        await wrapper.get('[data-testid="offline-trigger"]').trigger('click')
        await flushPromises()
        expect(wrapper.find('.alert-success').exists()).toBe(false)
        expect(wrapper.get('[data-testid="trigger-output"]').text()).toContain('本次测试未确认成功')
      }
      expect(wrapper.text()).toContain(expected)
      expect(wrapper.get('.technical-error').text()).toContain(detail)
    } finally { wrapper.unmount() }
  })

  it('ignores the slow initial target search after a newer query finishes', async () => {
    vi.useFakeTimers()
    let finishInitial!: (value: unknown[]) => void
    onlineMocks.searchTargets.mockImplementationOnce(() => new Promise(resolve => { finishInitial = resolve }))
      .mockResolvedValue([{ part_number: 'STM32F103RE', vendor: 'STMicroelectronics', installed: true, source: 'builtin' }])
    const wrapper = mount(OfflineFlashView)
    try {
      await wrapper.get('[data-testid="offline-target-search"]').setValue('STM32F103RE')
      await vi.advanceTimersByTimeAsync(151)
      await flushPromises()
      finishInitial([{ part_number: 'STM32F103RC', vendor: 'STMicroelectronics' }])
      await flushPromises()
      expect(wrapper.get('.target-results').text()).toContain('STM32F103RE')
      expect(wrapper.get('.target-results').text()).not.toContain('STM32F103RC')
    } finally { wrapper.unmount(); vi.useRealTimers() }
  })

  it('searches target suggestions while typing and supports keyboard selection', async () => {
    vi.useFakeTimers()
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RE', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'f103', file_name: 'STM32F10x_512.FLM', flash_base: '0x08000000', ram_base: '0x20000000',
      source_kind: 'existing', source_token: null, origin: '内置', available: true, on_probe: true,
    }])
    const wrapper = mount(OfflineFlashView, { attachTo: document.body })
    await flushPromises()
    onlineMocks.searchTargets.mockClear()

    const input = wrapper.get('[data-testid="offline-target-search"]')
    await input.trigger('focus')
    await input.setValue('STM32F103R')
    await vi.advanceTimersByTimeAsync(151)
    await flushPromises()

    expect(onlineMocks.searchTargets).toHaveBeenCalledWith('STM32F103R', { limit: 30 })
    expect(input.attributes('aria-expanded')).toBe('true')
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.text()).toContain('已选器件')
    expect(wrapper.text()).toContain('STM32F103RE')
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('shows security capability as loading before enabling a validated target', async () => {
    let resolveCapability: (value: unknown) => void = () => undefined
    offlineMocks.getSecurityStatus.mockImplementation(() => new Promise(resolve => { resolveCapability = resolve }))
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RE', vendor: 'STMicroelectronics', pack_id: null,
      pack_version: null, installed: true, source: 'builtin',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'f103', file_name: 'STM32F10x_512.FLM', flash_base: '0x08000000', ram_base: '0x20000000',
      source_kind: 'existing', source_token: null, origin: '内置', available: true, on_probe: true,
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    await wrapper.get('.target-result').trigger('click')
    await Promise.resolve()

    expect(wrapper.text()).toContain('正在检查器件支持')
    resolveCapability({
      model: 'V3', part_number: 'STM32F103RE', supported: true,
      unlock_supported: true, lock_supported: true, family: 'stm32f103-rdp1', reason: '',
      unlock_erases_flash: true, reversible_lock: true,
      voltage_options_mv: [1800, 3300, 5000], default_voltage_mv: 3300,
    })
    await flushPromises()

    expect(wrapper.text()).toContain('支持加锁/解锁')
    expect(wrapper.get('[data-testid="offline-unlock"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="offline-lock"]').attributes('disabled')).toBeUndefined()
  })

  it('loads dropped firmware into the offline workspace', async () => {
    const wrapper = mount(OfflineFlashView)
    await flushPromises()

    await wrapper.get('[data-testid="offline-firmware-drop-zone"]').trigger('drop', {
      dataTransfer: { files: [new File(['hex'], 'dropped.hex')] },
    })

    expect(wrapper.findAll('[data-testid="offline-firmware-row"]')).toHaveLength(1)
    expect(wrapper.get<HTMLInputElement>('.firmware-row .file-name').element.value).toBe('dropped.hex')
  })

  it('keeps same-range algorithms from different sources selectable', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'DEVICE_A', vendor: 'Vendor', pack_id: 'Vendor.Device_DFP',
      pack_version: '1.0.0', installed: true, source: 'bundle',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([
      {
        id: 'builtin', file_name: 'Device.FLM',
        flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'pack',
        source_token: 'catalog:bundle:one', origin: '内置 Pack', available: true, on_probe: false,
      },
      {
        id: 'custom', file_name: 'Device.FLM',
        flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'pack',
        source_token: 'custom:one', origin: '用户 FLM', available: true, on_probe: false,
      },
    ])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()

    await wrapper.get('.target-result').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="offline-firmware-drop-zone"]').trigger('drop', {
      dataTransfer: { files: [new File(['hex'], 'app.hex')] },
    })
    const options = wrapper.get('select[aria-label="固件使用的 FLM"]').findAll('option')
    expect(options.find(o => o.element.value === 'builtin')?.text()).toContain('内置 Pack')
    expect(options.find(o => o.element.value === 'custom')?.text()).toContain('用户 FLM')
    expect(wrapper.text()).not.toContain('已加载的 FLM')
    expect(wrapper.find('.algorithm-list').exists()).toBe(false)
  })

  it('adds multiple local FLMs from the firmware panel and routes one HEX by address', async () => {
    const local = [new File(['a'], 'internal.FLM'), new File(['b'], 'qspi.FLM')]
    pickerMocks.pickFlmFile.mockResolvedValueOnce(local)
    offlineMocks.inspectFlm.mockResolvedValueOnce({ flash_base: 0x08000000, flash_size: 0x80000 })
      .mockResolvedValueOnce({ flash_base: 0x90000000, flash_size: 0x1000000 })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    const panel = wrapper.get('[data-testid="offline-firmware-drop-zone"]')
    await panel.get('[data-testid="offline-add-flm"]').trigger('click')
    await flushPromises()
    const input = panel.get('[data-testid="offline-firmware-input"]')
    Object.defineProperty(input.element, 'files', { value: [new File(['hex'], 'mixed.hex')] })
    await input.trigger('change')
    await flushPromises()
    expect(panel.get('.firmware-fields select').text()).toContain('internal.FLM')
    expect(panel.get('.firmware-fields select').text()).toContain('qspi.FLM')
    expect(panel.get<HTMLSelectElement>('.firmware-fields select').element.value).toBe('@address')
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    const [payload, images, loaders] = offlineMocks.preview.mock.lastCall!
    expect(images).toHaveLength(1)
    expect(loaders).toEqual(local)
    expect(payload.algorithms.map((a: {flash_base: string}) => a.flash_base)).toEqual(['0x08000000', '0x90000000'])
    expect(payload.firmwares[0].algorithm_ids).toEqual(payload.algorithms.map((a: {id: string}) => a.id))
    expect(wrapper.find('.algorithm-panel').exists()).toBe(false)
  })

  it('deploys only algorithms referenced by the flash sequence', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RC', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([
      {
        id: 'used', file_name: 'STM32F10x_512.FLM', flash_base: '0x08000000', ram_base: '0x20000000',
        source_kind: 'existing', source_token: null, origin: 'MCU profile', available: true, on_probe: true,
      },
      {
        id: 'unused', file_name: 'STM32F10x_1024.FLM', flash_base: '0x08000000', ram_base: '0x20000000',
        source_kind: 'existing', source_token: null, origin: 'MCU profile', available: false, on_probe: false,
      },
    ])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'firmware.hex')],
    })
    await input.trigger('change')
    await wrapper.get('select.compact-input').setValue('used')
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    expect(offlineMocks.deploy.mock.calls[0][0].algorithms).toEqual([
      expect.objectContaining({ id: 'used', file_name: 'STM32F10x_512.FLM' }),
    ])
  })

  it('shows an actionable warning when the selected FLM is unavailable', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RC', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'missing', file_name: 'STM32F10x_1024.FLM', flash_base: '0x08000000', ram_base: '0x20000000',
      source_kind: 'existing', source_token: null, origin: 'MCU profile', available: false, on_probe: false,
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'firmware.hex')],
    })
    await input.trigger('change')

    expect(wrapper.get('[data-testid="offline-selection-warning"]').text()).toContain('STM32F10x_1024.FLM')
    expect(wrapper.get('option[value="missing"]').text()).toContain('不可用')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
  })

  it('triggers the deployed V4 script by its configured file name', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RC', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'profile-stm32f1', file_name: 'STM32F10x_1024.FLM',
      flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'existing',
      source_token: null, origin: 'MCU profile', available: true, on_probe: true,
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')

    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'firmware.hex')],
    })
    await input.trigger('change')
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="offline-trigger"]').trigger('click')
    await flushPromises()

    expect(confirm).not.toHaveBeenCalled()
    expect(offlineMocks.trigger).toHaveBeenCalledWith(
      'V4',
      'factory-download.py',
      expect.any(Function),
      undefined, {}, undefined, undefined, undefined,
    )

    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    await flushPromises()

    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('offline_download.py')
  })

  it('generates the preview automatically before deploying', async () => {
    offlineMocks.preview.mockResolvedValue({
      model: 'V4',
      script_name: 'factory-download.py',
      script: '# generated preview',
    })
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RC', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'profile-stm32f1', file_name: 'STM32F10x_1024.FLM',
      flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'existing',
      source_token: null, origin: 'MCU profile', available: true, on_probe: true,
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'firmware.hex')],
    })
    await input.trigger('change')

    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    expect(offlineMocks.preview).toHaveBeenCalledOnce()
    expect(offlineMocks.preview.mock.invocationCallOrder[0]).toBeLessThan(
      offlineMocks.deploy.mock.invocationCallOrder[0],
    )
    expect(wrapper.text()).not.toContain('# generated preview')
  })

  it('queries a lost deployment response without submitting again', async () => {
    offlineMocks.preview.mockResolvedValue({
      model: 'V4',
      script_name: 'factory-download.py',
      script: '# generated preview',
    })
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RC', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'profile-stm32f1', file_name: 'STM32F10x_1024.FLM',
      flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'existing',
      source_token: null, origin: 'MCU profile', available: true, on_probe: true,
    }])
    offlineMocks.deploy.mockRejectedValueOnce(new Error('response lost'))
    offlineMocks.deploymentStatus.mockRejectedValueOnce(new Error('connection unavailable'))
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'firmware.hex')],
    })
    await input.trigger('change')

    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    const id = offlineMocks.deploy.mock.calls[0][3]
    expect(id).toBeTruthy()
    expect(wrapper.find('[data-testid="deployment-request-id"]').exists()).toBe(false)
    expect(offlineMocks.deploymentStatus).toHaveBeenCalledExactlyOnceWith(id)
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
    offlineMocks.deploymentStatus.mockResolvedValue({ state: 'succeeded', result: {
      status: 'deployed', model: 'V4', script_name: 'factory-download.py', files: ['app.hex'],
    } })
    await wrapper.get('[data-testid="deployment-query"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.deploymentStatus).toHaveBeenLastCalledWith(id)
    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('部署成功')
    expect(wrapper.find('[data-testid="deployment-query"]').exists()).toBe(false)
    offlineMocks.deploy.mockRejectedValueOnce(new Error('response lost again'))
    offlineMocks.deploymentStatus.mockRejectedValueOnce(new Error('No retained deployment'))
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('response lost again')
    expect(wrapper.text()).not.toContain('部署成功')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeDefined()
    expect(offlineMocks.deploy).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('confirms security choices immediately and sends the validated V3 recipe', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'GD32F303CET6', vendor: 'GigaDevice', pack_id: 'GigaDevice.GD32F30x_DFP',
      pack_version: '2.2.4', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'gd32-main', file_name: 'GD32F30x_HD.FLM',
      flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'existing',
      source_token: null, origin: '常用型号内置算法', available: true, on_probe: true,
    }])
    offlineMocks.getSecurityStatus.mockResolvedValue({
      model: 'V3', part_number: 'GD32F303CET6', supported: true,
      unlock_supported: true, lock_supported: true, family: 'gd32f303xe-spc', reason: '',
      unlock_erases_flash: true, reversible_lock: true,
      voltage_options_mv: [1800, 3300, 5000], default_voltage_mv: 3300,
    })
    offlineMocks.deploy.mockResolvedValue({
      status: 'deployed', model: 'V3', script_name: 'offline_download.py',
      files: ['python/offline_download.py'],
    })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()

    const unlock = wrapper.get<HTMLInputElement>('[data-testid="offline-unlock"]')
    await unlock.setValue(true)
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('永久删除芯片全部 Flash 数据')
    expect(unlock.element.checked).toBe(false)
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(unlock.element.checked).toBe(true)

    const voltage = wrapper.get<HTMLSelectElement>('[data-testid="offline-security-voltage"]')
    expect(voltage.findAll('option').map(option => option.text())).toEqual(['1.8 V', '3.3 V', '5 V'])
    await voltage.setValue('5000')
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('全部负载均可承受 5V')
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(voltage.element.value).toBe('5000')

    const lock = wrapper.get<HTMLInputElement>('[data-testid="offline-lock"]')
    await lock.setValue(true)
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('下载成功后写入读保护')
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('5V 可能损坏不耐受的目标板')
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(lock.element.checked).toBe(true)
    expect(confirm).not.toHaveBeenCalled()

    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'customer.hex')],
    })
    await input.trigger('change')

    const eraseAll = wrapper.get<HTMLInputElement>('[data-testid="offline-erase-all"]')
    await eraseAll.setValue(true)
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('未被所选固件覆盖的引导程序、参数和用户数据')
    expect(eraseAll.element.checked).toBe(false)
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(eraseAll.element.checked).toBe(true)

    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    expect(offlineMocks.deploy.mock.calls[0][0]).toEqual(expect.objectContaining({
      model: 'V3', target_part: 'GD32F303CET6',
      erase_all_before_download: true,
      unlock_before_download: true, lock_after_download: true,
      security_voltage_mv: 5000,
    }))
  })

  it('cancels a security choice and clears it when the model changes', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'GD32F303CET6', vendor: 'GigaDevice', pack_id: null,
      pack_version: null, installed: true, source: 'builtin',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'gd32-main', file_name: 'GD32F30x_HD.FLM',
      flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'existing',
      source_token: null, origin: '内置', available: true, on_probe: true,
    }])
    offlineMocks.getSecurityStatus.mockResolvedValue({
      model: 'V3', part_number: 'GD32F303CET6', supported: true,
      unlock_supported: true, lock_supported: true, family: 'gd32f303xe-spc', reason: '',
      unlock_erases_flash: true, reversible_lock: true,
      voltage_options_mv: [3300], default_voltage_mv: 3300,
    })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V3')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()

    const unlock = wrapper.get<HTMLInputElement>('[data-testid="offline-unlock"]')
    await unlock.setValue(true)
    await wrapper.get('[data-testid="confirmation-cancel"]').trigger('click')
    await flushPromises()
    expect(unlock.element.checked).toBe(false)

    await unlock.setValue(true)
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(unlock.element.checked).toBe(true)
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await flushPromises()
    expect(unlock.element.checked).toBe(false)
  })

  it.each(['bin', 'hex', 'elf', 'axf'])('selects the only FLM covering the whole %s image', async format => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'STM32F103RE', installed: true }])
    offlineMocks.listAlgorithms.mockResolvedValue([
      { id: 'main', file_name: 'main.FLM', flash_base: '0x08000000', flash_size: 524288, available: true, default: true },
      { id: 'opts', file_name: 'opts.FLM', flash_base: '0x1ffff800', flash_size: 16, available: true },
    ])
    onlineMocks.inspectImage.mockResolvedValue({ segments: [{ start: 0x08005000, end: 0x08021e00 }] })
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-firmware-drop-zone"]').trigger('drop', {
      dataTransfer: { files: [new File(['data'], `main.${format}`)] },
    })
    await flushPromises()
    const row = wrapper.get('[data-testid="offline-firmware-row"]')
    const select = row.get<HTMLSelectElement>('select')
    expect(select.element.value).toBe('main')
    if (format === 'bin') {
      const base = row.get('input[placeholder="BIN 基地址"]')
      await base.setValue('0x1ffff800')
      expect(select.element.value).toBe('opts')
      await base.setValue('0x0807fffe')
      expect(select.element.value).toBe('')
    }
  })

  it.each([
    ['S32K344', '0x00400000'], ['nRF52840xxAA', '0x00000000'], ['XMC4500', '0x0C000000'],
  ])('uses the selected %s program bank for a BIN, including address zero', async (part, base) => {
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: part, installed: true }])
    offlineMocks.listAlgorithms.mockResolvedValue([
      { id: 'code', file_name: 'Code.FLM', flash_base: base, flash_size: 32768, default: true, available: true },
      { id: 'data', file_name: 'Data.FLM', flash_base: '0x10001000', flash_size: 256, available: true },
    ])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-firmware-drop-zone"]').trigger('drop', {
      dataTransfer: { files: [new File(['image'], 'code.bin')] },
    })
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const row = wrapper.get('[data-testid="offline-firmware-row"]')
    expect(row.get<HTMLInputElement>('input[placeholder="BIN 基地址"]').element.value).toBe(base)
    expect(row.get<HTMLSelectElement>('select').element.value).toBe('code')
  })

  it('renders trigger output while the V4 command is still running', async () => {
    offlineMocks.preview.mockResolvedValue({
      model: 'V4', script_name: 'factory-download.py', script: '# preview',
    })
    let append!: (line: string) => void
    let finish!: () => void
    offlineMocks.trigger.mockImplementation(async (_model, _script, onLine) => {
      append = onLine
      onLine('erase started')
      await new Promise<void>(resolve => { finish = resolve })
      return { status: 'completed', lines: ['erase started', 'program finished'] }
    })
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'STM32F103RC', vendor: 'STMicroelectronics', pack_id: 'Keil.STM32F1xx_DFP',
      pack_version: '2.4.1', installed: true, source: 'installed',
    }])
    offlineMocks.listAlgorithms.mockResolvedValue([{
      id: 'profile-stm32f1', file_name: 'STM32F10x_1024.FLM',
      flash_base: '0x08000000', ram_base: '0x20000000', source_kind: 'existing',
      source_token: null, origin: 'MCU profile', available: true, on_probe: true,
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['hex'], 'firmware.hex')],
    })
    await input.trigger('change')
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="offline-trigger"]').trigger('click')
    await flushPromises()

    const log = wrapper.get<HTMLElement>('.trigger-log')
    expect(log.text()).toContain('erase started')
    Object.defineProperties(log.element, { scrollHeight: { value: 500 }, clientHeight: { value: 100 } })
    append('program 25%')
    await flushPromises()
    expect(log.element.scrollTop).toBe(500)
    log.element.scrollTop = 100
    await log.trigger('scroll')
    append('program 75%')
    await flushPromises()
    expect(log.element.scrollTop).toBe(100)
    log.element.scrollTop = 400
    await log.trigger('scroll')
    append('program finished')
    finish()
    await flushPromises()
    expect(log.text()).toContain('program finished')
    expect(log.element.scrollTop).toBe(500)
  })

  it('selects the FLM workspace per image and validates the V4 screen directory', async () => {
    offlineMocks.getStatus.mockResolvedValue({available: true, model: 'V4', mkp_v1: true, counter_v1: true, option_feature_page1: 24})
    onlineMocks.searchTargets.mockResolvedValue([{part_number: 'STM32H743IITx', installed: true}])
    const base = {file_name: 'H7.FLM', flash_base: '0x08000000', flash_size: 2097152, available: true,
      content_sha256: '1'.repeat(64), source_kind: 'pack', default: true}
    offlineMocks.listAlgorithms.mockResolvedValue([
      {...base, id: 'axi', source_token: 'axi', ram_base: '0x24000000', ram_size: 524288, catalog_source: 'daplink-builtin'},
      {...base, id: 'vendor', source_token: 'vendor', ram_base: '0x20000000', ram_size: 32768, catalog_source: 'installed-pack'},
    ])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-firmware-drop-zone"]').trigger('drop', {
      dataTransfer: { files: [new File(['bin'], 'app.bin')] },
    })
    await flushPromises()
    const select = wrapper.get<HTMLSelectElement>('select[aria-label="固件使用的 FLM"]')
    expect(select.element.value).toBe('vendor')
    expect(select.get('option[value="axi"]').text()).toContain('0x24000000')
    expect(select.get('option[value="vendor"]').text()).toContain('0x20000000')
    await select.setValue('axi')
    const folder = wrapper.get<HTMLInputElement>('[data-testid="offline-job-folder"]')
    expect(folder.element.value).toBe('STM32H743IITx')
    await folder.setValue('产线')
    expect(wrapper.get('[data-testid="offline-folder-error"]').exists()).toBe(true)
    await folder.setValue('Board Rev 1')
    expect(wrapper.find('[data-testid="offline-folder-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="offline-job-mode"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    const automatic = wrapper.get<HTMLInputElement>('[data-testid="offline-auto-program"]')
    expect(automatic.element.checked).toBe(false)
    await automatic.setValue(true)
    expect(automatic.element.checked).toBe(true)
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    const [payload] = offlineMocks.preview.mock.lastCall!
    expect(payload.algorithms).toEqual([expect.objectContaining({ id: 'axi', source_token: 'axi', ram_base: '0x24000000' })])
  })

  it.each([0x18, 0x38])('gates HPM JTAG tracking on the live capability page %i', async page => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', probe_id: 'hpmlink', mkp_v1: true,
      hpm_v1: true, counter_v1: true, option_feature_page1: page })
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin' }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('.MKP')
    expect(wrapper.get('[data-testid="offline-hpm-filename-update"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('脱机任务格式')
    expect(wrapper.get<HTMLInputElement>('[data-testid="offline-job-folder"]').element.value).toBe('HPM5301')
    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="offline-clock"]').exists()).toBe(false)
    expect(wrapper.get<HTMLInputElement>('[data-testid="offline-count-track"]').element.disabled).toBe(!(page & 32))
    if (page & 32) {
      await wrapper.get('[data-testid="offline-count-limit"]').setValue(1)
      await wrapper.get('[data-testid="offline-count-track"]').setValue(false)
      expect(wrapper.get('[data-testid="offline-count-limit"]').attributes('disabled')).toBeDefined()
    }
    await wrapper.get('[data-testid="offline-job-folder"]').setValue('Line A')
    await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
    expect(wrapper.get<HTMLInputElement>('[data-testid="offline-count-track"]').element.disabled).toBe(true)
    expect(wrapper.get<HTMLInputElement>('[data-testid="offline-job-folder"]').element.value).toBe('Line A')
  })

  it('groups ARM, JTAG and UART production controls and uses protocol-specific clock and count fields', async () => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', probe_id: 'probe', mkp_v1: true,
      hpm_v1: true, counter_v1: true, option_feature_page1: 0x1f8, flash_clocks_hz: { JTAG: [10000000, 20000000] } })
    onlineMocks.searchTargets.mockResolvedValue([{ part_number: 'HPM5301', vendor: 'HPMicro', installed: true }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    const field = (id: string) => wrapper.get('[data-testid="offline-' + id + '"]')
    const common = () => {
      const panel = field('program-settings').element
      for (const id of ['auto-program', 'count-track', 'count-limit']) expect(panel.contains(field(id).element)).toBe(true)
      expect(wrapper.text()).not.toContain('脱机任务格式')
    }
    const belowProtocol = (id: string) => expect(field('protocol').element.closest('label')?.nextElementSibling?.contains(field(id).element)).toBe(true)
    common()
    belowProtocol('clock')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    common()
    belowProtocol('jtag-clock')
    await field('jtag-clock').setValue('20000000')
    expect(field('jtag-clock').element).toHaveProperty('value', '20000000')
    const input = field('firmware-input')
    Object.defineProperty(input.element, 'files', { value: [new File(['abc'], 'app.bin')] })
    await input.trigger('change')
    await flushPromises()
    await field('count-limit').setValue(3)
    expect(field('deploy').attributes('disabled')).toBeUndefined()
    expect(field('deploy').text()).toBe('部署到下载器')
    expect(wrapper.text()).not.toContain('限次包自动加密。请连接')
    expect(wrapper.text()).not.toContain('当前下载方式或固件不支持累计计数')
    expect(wrapper.find('[data-testid="offline-issuer-file"]').exists()).toBe(false)
    await field('deploy').trigger('click')
    await flushPromises()
    expect(offlineMocks.deploy.mock.lastCall?.[0]).toMatchObject({firmwares: [expect.objectContaining({ original_name: 'app.bin' })], jtag_clock_hz: 20000000, max_success_count: 0})
    await field('protocol').setValue('hpm_rom_isp_uart')
    common()
    expect(wrapper.find('[data-testid="offline-jtag-clock"]').exists()).toBe(false)
    await field('count-track').setValue(false)
    await field('auto-program').setValue(true)
    expect(field('count-track').element).toHaveProperty('checked', true)
    expect(wrapper.find('[data-testid="isp-auto-rearm"]').exists()).toBe(false)
    await field('deploy').trigger('click')
    await flushPromises()
    expect(offlineMocks.preview.mock.lastCall?.[0]).toMatchObject({ programming_protocol: 'hpm_rom_isp_uart', automatic_programming: true, max_success_count: 0 })
    expect(offlineMocks.preview.mock.lastCall?.[0]).not.toHaveProperty('jtag_clock_hz')
    offlineMocks.deploy.mockResolvedValueOnce({ status: 'deployed', model: 'V4', task_format: 'hpm_v1',
      script_name: 'HPM5301/app.MKP', package_crc: 0x12345678 })
    offlineMocks.trigger.mockResolvedValueOnce({ status: 'completed', receipt: { detail: 0 }, lines: ["{'receipt': {'detail': 0}}"] })
    await field('deploy').trigger('click')
    await flushPromises()
    await field('trigger').trigger('click')
    await flushPromises()
    expect(offlineMocks.trigger.mock.lastCall?.slice(-2)).toEqual([0x12345678, 'hpm_v1'])
    expect(wrapper.get('[data-testid="trigger-output"]').text()).toContain('下载器已确认完成 · HPM5301/app.MKP')
  })

  it.each(['HPM5301xEGx', 'HPM5300', 'HPM5E31', 'HPM6280', 'HPM6E80', 'HPM6750', 'HPM6880', 'HPM6P81'])('previews and deploys %s ISP images with offset addresses and voltage presets', async part => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: part, vendor: 'HPMicro', installed: true, source: 'builtin',
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
    expect(wrapper.get('option[value="hpm_rom_isp_uart"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="trigger-output"]').text()).toContain('等待触发测试')
    expect(wrapper.find('[data-testid="offline-preview"]').exists()).toBe(false)
    await wrapper.get('[data-testid="isp-beep-duration"]').setValue(275)
    expect(wrapper.find('[data-testid="offline-clock"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('IDCODE 超时')
    expect(wrapper.text()).toContain('ROM 自动擦除并内部校验')
    expect(wrapper.findComponent(DeviceConfigurationPanel).exists()).toBe(false)
    expect(wrapper.get<HTMLSelectElement>('[data-testid="isp-baud-rate"]').element.value).toBe('2000000')
    expect(wrapper.findAll('[data-testid="isp-baud-rate"] option').map(option => option.attributes('value')))
      .toEqual(['115200', '1000000', '2000000', '5000000', '10000000'])
    await wrapper.get('[data-testid="isp-baud-rate"]').setValue('10000000')
    expect(wrapper.text()).not.toContain('给目标重新上电恢复默认速率')
    expect(wrapper.text()).not.toContain('档位依据下载器')
    expect(wrapper.find('[data-testid="isp-flash-size"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="isp-reset"] option').map(option => option.attributes('value')))
      .toEqual(['none', 'software', 'power_cycle'])
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true, value: [new File(['a'], 'MicroLink.bin'), new File(['b'], 'MicroLink.bin')],
    })
    await input.trigger('change')
    const rows = wrapper.findAll('[data-testid="offline-firmware-row"]')
    expect(rows).toHaveLength(2)
    expect(rows[0].get<HTMLInputElement>('input[placeholder="BIN 基地址"]').element.value).toBe('0x80000400')
    await rows[1].get('input[placeholder="BIN 基地址"]').setValue('0x80010400')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.preview).toHaveBeenCalledOnce()
    await wrapper.get('[data-testid="isp-reset"]').setValue('power_cycle')
    expect(wrapper.text()).toContain('断电持续时间（ms）')
    expect(wrapper.get<HTMLInputElement>('[data-testid="isp-voltage-3300"]').element.checked).toBe(true)
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="isp-voltage-1800"]').setValue(true)
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.preview.mock.lastCall![0].hpm_isp.completion.restore_voltage_mv).toBe(1800)
    await wrapper.get('[data-testid="isp-voltage-5000"]').setValue(true)
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('确定选择 5V')
    await wrapper.get('[data-testid="confirmation-cancel"]').trigger('click')
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('[data-testid="isp-voltage-1800"]').element.checked).toBe(true)
    await wrapper.get('[data-testid="isp-voltage-5000"]').setValue(true)
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.preview.mock.lastCall![0].hpm_isp.completion.restore_voltage_mv).toBe(5000)
    await wrapper.get('[data-testid="isp-reset"]').setValue('software')
    expect(wrapper.text()).not.toContain('断电持续时间（ms）')
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    expect(offlineMocks.preview.mock.lastCall![0].hpm_isp.completion.restore_voltage_mv).toBeNull()
    await wrapper.get('[data-testid="isp-reset"]').setValue('power_cycle')
    expect(wrapper.get<HTMLInputElement>('[data-testid="isp-voltage-3300"]').element.checked).toBe(true)
    expect(wrapper.find('[data-testid="offline-automatic-count"]').exists()).toBe(false)
    expect(wrapper.get<HTMLInputElement>('[data-testid="offline-auto-program"]').element.disabled).toBe(true)
    expect(wrapper.find('[data-testid="isp-confirm-cycles"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('等待目标退出 ISP')
    expect(wrapper.get('[data-testid="offline-deploy"]').attributes('disabled')).toBeUndefined()
    const deployButton = wrapper.get('[data-testid="offline-deploy"]')
    expect(deployButton.attributes('disabled')).toBeUndefined()
    await deployButton.trigger('click')
    await flushPromises()
    expect(offlineMocks.preview.mock.lastCall![0].auto_download_count).toBe(1)
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()
    const config = offlineMocks.deploy.mock.lastCall![0]
    expect(config.programming_protocol).toBe('hpm_rom_isp_uart')
    expect(config.target_part).toBe(part)
    expect(config.board).toBe(hpmFlashPreset(part).board || null)
    expect(config.hpm_isp.flash_size).toBeUndefined()
    expect(config.hpm_isp.baud_rate).toBe(10000000)
    expect(config.hpm_isp.nor_options).toEqual(['0xFCF90002', '0x6', '0x1000'])
    expect(config.hpm_isp.completion.restore_voltage_mv).toBe(3300)
    expect(config.hpm_isp.completion.beep_duration_ms).toBe(275)
    expect(wrapper.get('[data-testid="trigger-output"]').text()).toContain('等待触发测试')
    expect(config.auto_download_count).toBe(1)
    expect(config.hpm_isp.rearm_mode).toBe('isp_reconnect')
    expect(config.hpm_isp.confirm_reconnect_cycles).toBeUndefined()
    expect(config.firmwares.map((f: { base_address: string }) => f.base_address)).toEqual(['0x80000400', '0x80010400'])
    expect(config.firmwares.map((f: { file_name: string }) => f.file_name)).toEqual(['MicroLink.bin', 'MicroLink-2.bin'])
    let finish!: (value: { status: string; lines: string[] }) => void
    offlineMocks.trigger.mockImplementationOnce((_model, _name, onLine) => {
      onLine('import hpm')
      onLine('HPM_ISP {"schema":1,"event":"waiting","cycle":1,"total":10}')
      onLine('HPM_ISP {"schema":1,"event":"connected"}')
      return new Promise(resolve => { finish = resolve })
    })
    await wrapper.get('[data-testid="offline-trigger"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('恢复 3.3V')
    expect(offlineMocks.trigger).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="isp-connection"]').text()).toContain('ISP 在线')
    expect(wrapper.find('.script-preview').exists()).toBe(false)
    expect(wrapper.get('.trigger-log').text()).toBe('ISP waiting 1/10\nISP connected')
    expect(wrapper.get('.trigger-log').text()).not.toContain('import hpm')
    offlineMocks.trigger.mock.lastCall![2]('HPM_ISP {"schema":1,"event":"cycle_done","completed":1,"total":10}')
    await flushPromises()
    expect(wrapper.get('[data-testid="isp-connection"]').text()).toContain('ISP 在线')
    offlineMocks.trigger.mock.lastCall![2]('HPM_ISP {"schema":1,"event":"disconnected"}')
    await flushPromises()
    expect(wrapper.get('[data-testid="isp-connection"]').text()).toContain('等待 ISP 上线')
    expect(wrapper.get('[data-testid="isp-connection"]').classes()).toContain('bad')
    offlineMocks.trigger.mock.lastCall![2]('HPM_ISP {"schema":1,"event":"connected"}')
    await flushPromises()
    expect(wrapper.get('[data-testid="isp-connection"]').classes()).toContain('ok')
    expect(offlineMocks.trigger).toHaveBeenCalledTimes(1)
    finish({ status: 'unknown', lines: [] })
    await flushPromises()
    expect(wrapper.get('.trigger-log').text()).toContain('ISP connected')
    expect(wrapper.text()).toContain('运行结果未确认')
    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="offline-protocol"]').setValue('debug')
    expect(wrapper.find('[data-testid="hpm-isp-settings"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="offline-clock"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="offline-trigger"]').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('persists and restores the selected ISP baud preset', async () => {
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin',
    }])
    localStorage.setItem('mklink.offlineFlash.settings', JSON.stringify({ model: 'V4', ispBaudRate: 5000000 }))
    async function openIsp() {
      const wrapper = mount(OfflineFlashView)
      await flushPromises()
      await wrapper.get('.target-result').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
      return wrapper
    }
    let wrapper = await openIsp()
    expect(wrapper.get<HTMLSelectElement>('[data-testid="isp-baud-rate"]').element.value).toBe('5000000')
    await wrapper.get('[data-testid="isp-baud-rate"]').setValue('10000000')
    expect(JSON.parse(localStorage.getItem('mklink.offlineFlash.settings')!).ispBaudRate).toBe(10000000)
    wrapper.unmount()
    wrapper = await openIsp()
    expect(wrapper.get<HTMLSelectElement>('[data-testid="isp-baud-rate"]').element.value).toBe('10000000')
    wrapper.unmount()
  })

  it.each([0, -1, 1.5, 4294967296, '2M', null, 3456789, 4000000, 12500000])('uses the 2M default for invalid saved ISP baud %s', async savedBaud => {
    localStorage.setItem('mklink.offlineFlash.settings', JSON.stringify({ model: 'V4', ispBaudRate: savedBaud }))
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'HPM5301', vendor: 'HPMicro', installed: true, source: 'builtin',
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="offline-protocol"]').setValue('hpm_rom_isp_uart')
    expect(wrapper.get<HTMLSelectElement>('[data-testid="isp-baud-rate"]').element.value).toBe('2000000')
    wrapper.unmount()
  })

  it.each(['bin', 'hex'])('configures HPM %s download without Pack or FLM algorithms', async (format) => {
    offlineMocks.getStatus.mockResolvedValue({ available: true, model: 'V4', disk_path: 'G:/',
      flash_clocks_hz: { JTAG: [1000, 4000000, 10000000], SWD: [8000000, 10000000] } })
    onlineMocks.searchTargets.mockResolvedValue([{
      part_number: 'HPM5301xEGx', vendor: 'HPMicro', pack_id: null,
      pack_version: null, installed: true, source: 'builtin',
    }])
    const wrapper = mount(OfflineFlashView)
    await flushPromises()
    await wrapper.get('[data-testid="offline-model"]').setValue('V4')

    await wrapper.get('.target-result').trigger('click')
    await flushPromises()
    const clock = wrapper.get<HTMLSelectElement>('[data-testid="offline-clock"]')
    expect([...clock.element.options].map(o => Number(o.value))).toEqual([1000, 4000000, 10000000])
    const hz = format === 'bin' ? 1000 : 4000000
    await clock.setValue(String(hz))
    const input = wrapper.get('input[type="file"][multiple]')
    Object.defineProperty(input.element, 'files', {
      configurable: true,
      value: [new File(['firmware'], `app.${format}`)],
    })
    await input.trigger('change')
    await wrapper.get('[data-testid="offline-deploy"]').trigger('click')
    await flushPromises()

    expect(onlineMocks.installPack).not.toHaveBeenCalled()
    expect(offlineMocks.listAlgorithms).not.toHaveBeenCalled()
    expect(offlineMocks.deploy).toHaveBeenCalledOnce()
    const payload = offlineMocks.deploy.mock.calls[0][0]
    expect(payload.target_part).toBe('HPM5301xEGx')
    expect(payload.swd_clock_hz).toBe(hz)
    expect(payload.board).toBe('hpm5301evklite')
    expect(payload.hpm_flash_cfg).toEqual(['0xfcf90002U', '0x00000005U', '0x00001000U', '0xf3000000U'])
    expect(payload.algorithms).toEqual([])
    expect(payload.firmwares[0].algorithm_id).toBe('')
    expect(payload.firmwares[0].base_address).toBe(format === 'bin' ? '0x80000400' : null)
    expect(payload.firmwares[0].format).toBe(format)
  })
})
