import { flushPromises, mount } from '@vue/test-utils'
import { nextTick, reactive, readonly, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { sharedRuntime } from '../composables/useBackendHealth'
import { createMemoryHistory, createRouter } from 'vue-router'

const mocks = vi.hoisted(() => {
  const deviceStatus = {
    connected: false,
    state: 'disconnected',
    mcu: null,
    idcode: null,
    port: null,
    probe_id: null as string | null,
    connection_recovery: undefined as { state: string; attempts: number } | undefined,
    clock_hz: null as number | null,
    clock_warning: null as string | null,
    axf: { loaded: false },
  }

  return {
    deviceStatus,
    api: {
      listPorts: vi.fn(),
      getProfiles: vi.fn(),
      getConfig: vi.fn(),
      updateConfig: vi.fn(),
      refreshStatus: vi.fn(),
      connectDevice: vi.fn(),
      disconnectDevice: vi.fn(),
      parseAxf: vi.fn(),
      findRtt: vi.fn(),
      uploadFileSource: vi.fn(),
      trackUploadedSymbol: vi.fn(),
      probeFirmwareCheck: vi.fn(),
      upgradeProbeFirmware: vi.fn(),
      openExistingProbe: vi.fn(),
      downloadProbeFirmware: vi.fn(),
    },
    toastError: vi.fn(),
    toastSuccess: vi.fn(),
    toastWarn: vi.fn(),
    invoke: vi.fn(),
    loadDesktopSettings: vi.fn(),
    saveDesktopSettings: vi.fn(),
    pickSymbolFile: vi.fn(),
    refreshSymbolCatalog: vi.fn(),
    saveBlobFile: vi.fn(),
  }
})

vi.mock('../composables/useMklinkApi', () => ({
  useMklinkApi: () => ({ deviceStatus: readonly(ref(mocks.deviceStatus)), ...mocks.api }),
}))

vi.mock('../composables/useToast', () => ({
  useToast: () => ({ error: mocks.toastError, success: mocks.toastSuccess, warn: mocks.toastWarn }),
}))

vi.mock('@tauri-apps/api/core', () => ({ invoke: mocks.invoke }))

vi.mock('../lib/runtimeEndpoint', () => ({
  REMOTE_WINDOW_ID: null,
  IS_REMOTE: false, IS_TAURI: true }))

vi.mock('../lib/desktopSettings', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/desktopSettings')>(),
  loadDesktopSettings: mocks.loadDesktopSettings,
  saveDesktopSettings: mocks.saveDesktopSettings,
}))

vi.mock('../lib/filePicker', () => ({
  pickSymbolFile: mocks.pickSymbolFile,
}))

vi.mock('../lib/downloadTextFile', () => ({
  saveBlobFile: mocks.saveBlobFile,
}))

vi.mock('../composables/useSymbolCatalog', () => ({
  useSymbolCatalog: () => ({ ensureLoaded: mocks.refreshSymbolCatalog }),
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

async function mountView(props: { embedded?: boolean; section?: 'local' | 'files' | 'firmware' | 'runtime' } = {}) {
  const { default: ConfigView } = await import('./ConfigView.vue')
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/config', name: 'config', component: { template: '<div />' } },
  ] })
  await router.push('/config')
  await router.isReady()
  const wrapper = mount(ConfigView, {
    props,
    global: {
      plugins: [router],
      stubs: {
        FirmwareUpdateModal: true,
        RuntimePanel: true,
        ConnectionClockControl: true,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('ConfigView', () => {
  function identifiedPorts() {
    return [
      { device: 'TEST_PORT_A', probe_id: 'usb-a', description: 'Probe A', manufacturer: 'MicroKeen' },
      { device: 'TEST_PORT_B', probe_id: 'usb-b', description: 'Probe B', manufacturer: 'MicroKeen' },
    ]
  }

  it.each([
    { reason: 'probe_not_found' },
    { reason: 'probe_missing', available_count: 0 },
  ])('explains an empty Auto Search and allows the refreshed command port ($reason)', async detail => {
    sharedRuntime.value = true
    mocks.api.listPorts.mockResolvedValueOnce([]).mockResolvedValue([{
      device: 'COM6', description: 'MKLink Python Console', manufacturer: 'MicroKeen',
      probe_id: 'local-legacy', identity_stable: false,
    }])
    mocks.api.connectDevice.mockRejectedValueOnce({ detail })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.toastError).toHaveBeenCalledWith(expect.stringContaining('未发现 MKLink 命令端口'))
    expect(mocks.api.connectDevice).toHaveBeenCalledExactlyOnceWith({
      restore_last: true, axf: 'C:\\saved\\app.axf',
    })
    expect(wrapper.find('[data-testid="missing-probe"]').exists()).toBe(false)
    await wrapper.get('[data-testid="local-port"]').setValue('COM6')
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenLastCalledWith(expect.objectContaining({
      port: 'COM6', probe: 'local-legacy',
    }))
    expect(mocks.api.upgradeProbeFirmware).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('opens a local connection without a model selector or MCU override', async () => {
    sharedRuntime.value = true
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="connection-mcu"]').exists()).toBe(false)
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      port: 'TEST_PORT_B', probe: 'usb-b',
    }))
    expect(mocks.api.connectDevice.mock.lastCall![0]).not.toHaveProperty('mcu')
    wrapper.unmount()
  })

  it('shows the connected target from device status and restores its own profile after port re-enumeration', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: true, port: 'TEST_PORT_B', probe_id: 'usb-b', mcu: 'S32K314' })
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    expect(wrapper.get('[data-testid="connected-mcu"]').text()).toContain('S32K314')
    expect(wrapper.find('[data-testid="connection-mcu"]').exists()).toBe(false)
    mocks.api.listPorts.mockResolvedValue([{ ...identifiedPorts()[1], device: 'TEST_PORT_NEW' }])
    reactive(mocks.deviceStatus).connected = false
    await flushPromises()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      port: 'TEST_PORT_NEW', probe: 'usb-b', restore_last: true,
    }))
    expect(mocks.api.connectDevice.mock.lastCall![0]).not.toHaveProperty('mcu')
    wrapper.unmount()
  })

  it('pins the lost connected device instead of searching for the remaining other probe', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: true, port: 'TEST_PORT_B', probe_id: 'usb-b' })
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    mocks.api.listPorts.mockResolvedValue([identifiedPorts()[0]])
    reactive(mocks.deviceStatus).connected = false
    await flushPromises()
    expect(wrapper.get('[data-testid="missing-probe"]').exists()).toBe(true)
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).not.toHaveBeenCalled()
    expect(mocks.toastError).toHaveBeenCalledWith(expect.stringContaining('不会自动连接其他下载器'))
    wrapper.unmount()
  })

  it('retains a missing bound identity when opening settings after recovery expired', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: false, probe_id: 'usb-b',
      connection_recovery: { state: 'expired', attempts: 0 } })
    mocks.api.listPorts.mockResolvedValue([identifiedPorts()[0]])
    const wrapper = await mountView()
    expect(wrapper.get('[data-testid="missing-probe"]').exists()).toBe(true)
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('pins an expired identity before the initial config request finishes', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { probe_id: 'usb-b', connection_recovery: { state: 'expired', attempts: 0 } })
    const config = deferred<{ com_port: string }>()
    mocks.api.getConfig.mockReturnValueOnce(config.promise)
    mocks.api.listPorts.mockResolvedValue([identifiedPorts()[0]])
    const wrapper = await mountView()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).not.toHaveBeenCalled()
    config.resolve({ com_port: 'TEST_PORT_A' })
    await flushPromises()
    expect(wrapper.get('[data-testid="missing-probe"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('pins late expired status until the user chooses Auto Search', async () => {
    sharedRuntime.value = true
    mocks.deviceStatus.probe_id = 'lobby'
    mocks.api.listPorts.mockResolvedValue([identifiedPorts()[0]])
    const wrapper = await mountView()
    const status = reactive(mocks.deviceStatus)
    status.probe_id = 'usb-b'
    status.connection_recovery = { state: 'expired', attempts: 0 }
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="local-port"]').setValue('')
    status.connection_recovery = undefined
    await nextTick()
    status.connection_recovery = { state: 'expired', attempts: 1 }
    await nextTick()
    expect(wrapper.find('[data-testid="missing-probe"]').exists()).toBe(false)
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledExactlyOnceWith({ restore_last: true, axf: 'C:\\saved\\app.axf' })
    wrapper.unmount()
  })

  it('keeps the lost identity while its port refresh is pending and no COM number is known', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: true, port: 'TEST_PORT_B', probe_id: 'usb-b' })
    mocks.api.getConfig.mockResolvedValue({})
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    const ports = deferred<ReturnType<typeof identifiedPorts>>()
    mocks.api.listPorts.mockReturnValueOnce(ports.promise)
    reactive(mocks.deviceStatus).connected = false
    await nextTick()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    expect(mocks.api.connectDevice).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ probe: 'usb-b' }))
    ports.resolve(identifiedPorts())
    await flushPromises()
    wrapper.unmount()
  })

  it('does not let a late saved COM replace a pinned probe after unexpected loss', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: true, port: 'TEST_PORT_B', probe_id: 'usb-b' })
    const config = deferred<{ com_port: string }>()
    mocks.api.getConfig.mockReturnValueOnce(config.promise)
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    mocks.api.listPorts.mockResolvedValue([identifiedPorts()[0]])
    reactive(mocks.deviceStatus).connected = false
    await flushPromises()
    config.resolve({ com_port: 'TEST_PORT_A' })
    await flushPromises()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="missing-probe"]').exists()).toBe(true)
    expect(mocks.api.connectDevice).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('requires an intentional switch from a missing selection to Auto Search', async () => {
    sharedRuntime.value = true
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    const ports = wrapper.get<HTMLSelectElement>('[data-testid="local-port"]')
    await ports.setValue('TEST_PORT_B')
    mocks.api.listPorts.mockResolvedValue([])
    mocks.api.connectDevice.mockRejectedValueOnce({ detail: { reason: 'probe_missing', available_count: 0 } })
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.toastError).toHaveBeenCalledWith(expect.stringContaining('不会自动连接其他下载器'))
    expect(ports.element.selectedOptions[0]!.disabled).toBe(true)
    expect(ports.element.value).not.toBe('')
    await ports.setValue('')
    expect(wrapper.find('[data-testid="missing-probe"]').exists()).toBe(false)
    expect(mocks.api.connectDevice).toHaveBeenCalledOnce()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice.mock.lastCall![0]).toEqual({ restore_last: true, axf: 'C:\\saved\\app.axf' })
    wrapper.unmount()
  })

  it('refreshes a lost selection without following a COM port reused by another probe', async () => {
    sharedRuntime.value = true
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    mocks.api.connectDevice.mockRejectedValueOnce(Object.assign(new Error('missing'), {
      detail: { reason: 'probe_missing' },
    }))
    const wrapper = await mountView()
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    mocks.api.listPorts.mockResolvedValue([{ ...identifiedPorts()[0], device: 'TEST_PORT_B' }])
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledWith(expect.objectContaining({ probe: 'usb-b', port: 'TEST_PORT_B' }))
    expect(wrapper.get('[data-testid="missing-probe"]').text()).toContain('原下载器已不可用')
    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.selectedOptions[0]!.disabled).toBe(true)
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledTimes(1)
    // An intentional new selection may use the same port, with the new identity.
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenLastCalledWith(expect.objectContaining({ probe: 'usb-a' }))
    wrapper.unmount()
  })

  it('follows the same explicitly selected probe when its COM number changes', async () => {
    sharedRuntime.value = true
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    const wrapper = await mountView()
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    mocks.api.listPorts.mockResolvedValue([{ ...identifiedPorts()[1], device: 'TEST_PORT_NEW' }])
    await wrapper.get('[data-testid="refresh-ports"]').trigger('click')
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value).toBe('TEST_PORT_NEW')
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledWith(expect.objectContaining({ probe: 'usb-b', port: 'TEST_PORT_NEW' }))
    wrapper.unmount()
  })

  it('keeps the current connection when another window owns the selected probe', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: true, port: 'TEST_PORT_A' })
    mocks.api.listPorts.mockResolvedValue(identifiedPorts())
    mocks.api.connectDevice.mockRejectedValueOnce(Object.assign(new Error('occupied'), {
      detail: { reason: 'probe_in_use' },
    }))
    const wrapper = await mountView()
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.disconnectDevice).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="connected-port"]').text()).toContain('TEST_PORT_A')
    expect(mocks.toastWarn).toHaveBeenCalledWith(expect.stringContaining('已有连接'))
    await wrapper.get('[data-testid="open-existing-probe"]').trigger('click')
    expect(mocks.api.openExistingProbe).toHaveBeenCalledWith('usb-b')
    expect(mocks.api.connectDevice).toHaveBeenCalledTimes(1)
    expect(mocks.api.disconnectDevice).not.toHaveBeenCalled()
    expect(mocks.deviceStatus.connected).toBe(true)
    wrapper.unmount()
  })

  it('opens firmware settings from navigation without starting an upgrade', async () => {
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-upgrade-panel"]').exists()).toBe(true)
    expect(wrapper.vm.$route.query.section).toBe('firmware')
    expect(mocks.api.upgradeProbeFirmware).not.toHaveBeenCalled()
    expect(mocks.api.downloadProbeFirmware).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('places shared clock selection in connection settings without resubmitting it when saving a port', async () => {
    mocks.api.getConfig.mockResolvedValue({ com_port: 'TEST_PORT_A', swd_clock: '4000000', debug_speed: 'low', mcu_key: 'stm32f1' })
    const wrapper = await mountView()
    expect(wrapper.find('[data-testid="local-device-panel"] connection-clock-control-stub').exists()).toBe(true)
    expect(wrapper.find('[data-testid="dashboard-clock-location"]').exists()).toBe(false)
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await flushPromises()
    expect(mocks.api.updateConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.updateConfig.mock.calls[0]![0]).not.toHaveProperty('swd_clock')
    expect(mocks.api.updateConfig.mock.calls[0]![0]).not.toHaveProperty('debug_speed')
    expect(mocks.api.updateConfig.mock.calls[0]![0]).not.toHaveProperty('mcu_key')
    wrapper.unmount()
  })

  it('keeps connection and port changes disabled until the shared clock save settles', async () => {
    const wrapper = await mountView()
    const clock = wrapper.findComponent({ name: 'ConnectionClockControl' })
    clock.vm.$emit('busy', true)
    await flushPromises()
    expect(wrapper.get('[data-testid="connect-local"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="local-port"]').attributes('disabled')).toBeDefined()
    clock.vm.$emit('busy', false)
    await flushPromises()
    expect(wrapper.get('[data-testid="connect-local"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it.each(['TEST_PORT_B', ''])('keeps user selection %s when initial config arrives late', async selected => {
    sharedRuntime.value = true
    const pending = deferred<any>()
    mocks.api.getConfig.mockReturnValueOnce(pending.promise)
    const wrapper = await mountView()
    await wrapper.get('[data-testid="local-port"]').setValue(selected)
    pending.resolve({ com_port: 'TEST_PORT_A', swd_clock: '2000000' })
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value).toBe(selected)
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledWith(expect.objectContaining(
      selected ? { port: selected } : { restore_last: true },
    ))
    wrapper.unmount()
  })

  it('keeps a connection result when initial config arrives late', async () => {
    sharedRuntime.value = true
    const pending = deferred<any>()
    mocks.api.getConfig.mockReturnValueOnce(pending.promise)
    mocks.api.connectDevice.mockResolvedValueOnce({ port: 'TEST_PORT_B' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    pending.resolve({ com_port: 'TEST_PORT_A', swd_clock: '2000000' })
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value).toBe('TEST_PORT_B')
    wrapper.unmount()
  })

  it('switches a shared probe while the current target remains connected', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: true, port: 'TEST_PORT_A' })
    const wrapper = await mountView()
    expect(wrapper.get('[data-testid="connect-local"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    expect(wrapper.findComponent({ name: 'ConnectionClockControl' }).props('disabled')).toBe(true)
    expect(wrapper.get('[data-testid="connect-local"]').text()).toContain('切换下载器')
    expect(wrapper.get('[data-testid="connect-local"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()
    expect(mocks.api.connectDevice).toHaveBeenCalledWith(expect.objectContaining({ port: 'TEST_PORT_B' }))
    expect(mocks.api.disconnectDevice).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('allows clock configuration after selecting a port before connecting', async () => {
    sharedRuntime.value = true
    Object.assign(mocks.deviceStatus, { connected: false, port: null })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    expect(wrapper.findComponent({ name: 'ConnectionClockControl' }).props('disabled')).toBe(false)
    expect(wrapper.text()).not.toContain('请先切换下载器')
    wrapper.unmount()
  })

  beforeEach(() => {
    sharedRuntime.value = false
    vi.clearAllMocks()
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    mocks.api.parseAxf.mockReset()
    mocks.api.findRtt.mockReset()
    Object.assign(mocks.deviceStatus, {
      connected: false,
      probe_id: null,
      connection_recovery: undefined,
      state: 'disconnected',
      mcu: null,
      idcode: null,
      port: null,
      clock_hz: null,
      clock_warning: null,
      axf: { loaded: false },
    })
    mocks.api.listPorts.mockResolvedValue([
      { device: 'TEST_PORT_A', description: 'MKLink A', manufacturer: 'MicroLink', vid: 1, pid: 2 },
      { device: 'TEST_PORT_B', description: 'MKLink', manufacturer: 'MicroLink', vid: 1, pid: 2 },
    ])
    mocks.api.getConfig.mockResolvedValue({ com_port: 'TEST_PORT_A', swd_clock: '2000000' })
    mocks.api.getProfiles.mockResolvedValue([{ key: 's32k314', name: 'S32K314' }])
    mocks.api.updateConfig.mockResolvedValue({})
    mocks.api.connectDevice.mockResolvedValue({})
    mocks.api.disconnectDevice.mockResolvedValue(undefined)
    mocks.api.parseAxf.mockResolvedValue({
      loaded: true,
      axf_path: 'C:\\saved\\app.axf',
      variable_count: 3,
    })
    mocks.api.findRtt.mockResolvedValue({ found: false, addr: null })
    mocks.api.uploadFileSource.mockResolvedValue({ path: '' })
    mocks.refreshSymbolCatalog.mockResolvedValue(undefined)
    mocks.api.probeFirmwareCheck.mockResolvedValue({ status: 'ok' })
    mocks.api.upgradeProbeFirmware.mockResolvedValue({ status: 'up_to_date' })
    mocks.api.downloadProbeFirmware.mockResolvedValue({
      blob: new Blob(['uf2']),
      filename: 'MicroLink_V3.3.7.uf2',
      version: 'V3.3.7',
      source: 'github',
    })
    mocks.invoke.mockResolvedValue({ status: 'completed' })
    mocks.saveBlobFile.mockResolvedValue(true)
    mocks.loadDesktopSettings.mockReturnValue({
      version: 1,
      symbolPath: 'C:\\saved\\app.axf',
      rttAddress: '',
      transmitMode: 'text',
      lineEnding: '',
      sendHistory: [],
    })
    mocks.saveDesktopSettings.mockImplementation((_storage: Storage, next: any) => {
      mocks.loadDesktopSettings.mockReturnValue({ ...next })
      window.dispatchEvent(new CustomEvent('mklink:desktop-settings-changed'))
      return { ...next }
    })
    mocks.pickSymbolFile.mockResolvedValue(null)
    vi.spyOn(window, 'open').mockImplementation(() => null)
    vi.stubGlobal('confirm', vi.fn().mockReturnValue(true))
  })

  it('renders one four-section workspace with Local Device selected by default', async () => {
    const wrapper = await mountView()

    expect(wrapper.findAll('[data-testid="config-section"]')).toHaveLength(3)
    expect(wrapper.get('[data-testid="config-section-local"]').attributes('aria-current')).toBe('page')
    expect(wrapper.get('[data-testid="local-device-panel"]').exists()).toBe(true)

    const text = wrapper.text()
    expect(text).not.toContain('项目概览')
    expect(text).not.toContain('最近项目')
    expect(text).not.toContain('MCU 类型')
    expect(text).not.toContain('MCU 提示')
    expect(text).not.toContain('高级配置 (RTT)')
    expect(text).not.toContain('探针电源与重启')
    expect(text).not.toContain('VCC')
    expect(text).not.toContain('重启 MKLink')
    expect(wrapper.find('[data-testid="probe-controls"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="device-status"]').exists()).toBe(false)
  })

  it('runs elevated USB port actions only after the in-app confirmation', async () => {
    const wrapper = await mountView()

    await wrapper.get('[data-testid="rename-usb-ports"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('管理员权限')
    expect(mocks.invoke).not.toHaveBeenCalledWith('rename_usb_ports', { action: 'apply' })
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(mocks.invoke).toHaveBeenCalledWith('rename_usb_ports', { action: 'apply' })
    expect(mocks.toastSuccess).toHaveBeenCalledWith(expect.stringContaining('端口名称处理完成'))

    await wrapper.get('[data-testid="restore-usb-ports"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('管理员权限')
    expect(mocks.invoke).not.toHaveBeenCalledWith('rename_usb_ports', { action: 'restore' })
    await wrapper.get('[data-testid="confirmation-accept"]').trigger('click')
    await flushPromises()
    expect(mocks.invoke).toHaveBeenCalledWith('rename_usb_ports', { action: 'restore' })
    expect(mocks.toastSuccess).toHaveBeenCalledWith(expect.stringContaining('端口名称已恢复'))
    expect(wrapper.get('[data-testid="usb-port-naming"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it.each(['rename-usb-ports', 'restore-usb-ports'])('does not elevate %s when confirmation is cancelled or the view closes', async button => {
    const wrapper = await mountView()
    await wrapper.get(`[data-testid="${button}"]`).trigger('click')
    await wrapper.get('[data-testid="confirmation-cancel"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false)
    await wrapper.get(`[data-testid="${button}"]`).trigger('click')
    wrapper.unmount()
    await flushPromises()
    expect(mocks.invoke.mock.calls.filter(([command]) => command === 'rename_usb_ports')).toEqual([])
  })

  it('distinguishes readable variables from DWARF type definitions', async () => {
    mocks.deviceStatus.axf = {
      loaded: true,
      axf_path: 'C:\\saved\\app.axf',
      variable_count: 801,
      struct_count: 150,
      enum_count: 12,
    }

    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    expect(wrapper.text()).toContain('801 个固定可读变量')
    expect(wrapper.text()).toContain('150 种结构体类型')
    expect(wrapper.text()).toContain('12 种枚举类型')
  })

  it('shows the active symbol source when the edited path is not loaded', async () => {
    mocks.deviceStatus.axf = {
      loaded: true,
      axf_path: 'C:\\old\\firmware.axf',
      variable_count: 801,
      struct_count: 150,
      enum_count: 12,
    }

    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    expect(wrapper.get('[data-testid="symbol-source-state"]').text()).toContain('待解析')
    expect(wrapper.get('[data-testid="active-symbol-path"]').text())
      .toContain('C:\\old\\firmware.axf')
  })

  it('uses the restored port as a soft preference when connecting', async () => {
    const wrapper = await mountView()

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(mocks.api.connectDevice).toHaveBeenCalledWith({
      restore_last: true,
      axf: 'C:\\saved\\app.axf',
    })
    expect(mocks.api.connectDevice.mock.calls[0][0]).not.toHaveProperty('mcu')
  })

  it('shows Auto Search and discovers on connect when no port has been saved', async () => {
    mocks.api.getConfig.mockResolvedValue({})
    const wrapper = await mountView()

    const portSelect = wrapper.get<HTMLSelectElement>('[data-testid="local-port"]')
    expect(portSelect.element.value).toBe('')
    expect(portSelect.text()).toContain('自动搜索')

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(mocks.api.connectDevice).toHaveBeenCalledWith({
      restore_last: true,
      axf: 'C:\\saved\\app.axf',
    })
  })

  it('falls back to Auto Search after a restored connection fails', async () => {
    mocks.api.connectDevice
      .mockRejectedValueOnce(new Error('saved port unavailable'))
      .mockResolvedValueOnce({ port: 'TEST_PORT_B' })
    const wrapper = await mountView()

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value).toBe('')

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(mocks.api.connectDevice).toHaveBeenNthCalledWith(2, {
      restore_last: true,
      axf: 'C:\\saved\\app.axf',
    })
    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value)
      .toBe('TEST_PORT_B')
  })

  it('shows Auto Search when the restored port is no longer available', async () => {
    mocks.api.listPorts.mockResolvedValue([
      { device: 'TEST_PORT_B', description: 'MKLink', manufacturer: 'MicroLink', vid: 1, pid: 2 },
    ])
    const wrapper = await mountView()

    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value).toBe('')
    expect(wrapper.get('[data-testid="local-port"]').text()).toContain('自动搜索')
  })

  it('keeps a port selected in the current session as a strict connection target', async () => {
    const wrapper = await mountView()

    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await flushPromises()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(mocks.api.connectDevice).toHaveBeenCalledWith({
      port: 'TEST_PORT_B',
      axf: 'C:\\saved\\app.axf',
    })
  })

  it('shows shared owners and opens management without evicting them', async () => {
    sharedRuntime.value = true
    mocks.deviceStatus.connected = true
    mocks.api.disconnectDevice.mockRejectedValueOnce(Object.assign(new Error('shared'), {
      detail: { reason: 'shared_clients_attached', clients: [{ name: 'VS Code', kind: 'mcp' }] },
    }))
    const wrapper = await mountView()
    await wrapper.get('[data-testid="disconnect-local"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="connection-owners"]').text()).toContain('VS Code (mcp)')
    expect(mocks.toastError).not.toHaveBeenCalled()
    expect(mocks.api.disconnectDevice).toHaveBeenCalledOnce()
    await wrapper.get('[data-testid="manage-connection-owners"]').trigger('click')
    expect(wrapper.get('[data-testid="config-section-runtime"]').attributes('aria-current')).toBe('page')
    expect(mocks.api.disconnectDevice).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('preserves a failed strict selection for the next attempt', async () => {
    mocks.api.connectDevice
      .mockRejectedValueOnce(new Error('selected port unavailable'))
      .mockResolvedValueOnce({ port: 'TEST_PORT_A' })
    const wrapper = await mountView()

    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await flushPromises()
    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(mocks.api.connectDevice).toHaveBeenNthCalledWith(1, {
      port: 'TEST_PORT_B',
      axf: 'C:\\saved\\app.axf',
    })
    expect(wrapper.get<HTMLSelectElement>('[data-testid="local-port"]').element.value).toBe('TEST_PORT_B')

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect(mocks.api.connectDevice).toHaveBeenNthCalledWith(2, {
      port: 'TEST_PORT_B',
      axf: 'C:\\saved\\app.axf',
    })
  })

  it('persists Auto Search by clearing the configured port', async () => {
    const wrapper = await mountView()

    await wrapper.get('[data-testid="local-port"]').setValue('')
    await flushPromises()

    expect(mocks.api.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      com_port: '',
    }))
  })

  it('fills the detected serial port after an automatic connection succeeds', async () => {
    mocks.api.getConfig.mockResolvedValue({})
    mocks.api.connectDevice.mockResolvedValue({ port: 'TEST_PORT_B' })
    const wrapper = await mountView()

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    await flushPromises()

    expect((wrapper.get('[data-testid="local-port"]').element as HTMLSelectElement).value)
      .toBe('TEST_PORT_B')
  })

  it('keeps an uncertain save visible without resending after a lost response', async () => {
    const wrapper = await mountView()
    mocks.api.updateConfig.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    vi.useFakeTimers()
    try {
      await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(1500)
      await flushPromises()
      expect(mocks.api.updateConfig).toHaveBeenCalledTimes(1)
      expect(wrapper.get('[data-testid="local-auto-save"]').text()).toContain('保存未确认')
      expect(mocks.toastError).toHaveBeenCalledWith(expect.stringContaining('Failed to fetch'))
      expect(wrapper.get('[data-testid="local-port"]').attributes('disabled')).toBeUndefined()

      mocks.api.updateConfig.mockResolvedValueOnce({ swd_clock: '2000000' })
      await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_A')
      await flushPromises()
      expect(mocks.api.updateConfig).toHaveBeenCalledTimes(2)
      expect(wrapper.get('[data-testid="local-auto-save"]').text()).toContain('已自动保存')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('admits one save at a time and disables editable connection settings until it settles', async () => {
    const wrapper = await mountView()
    const pending = deferred<any>()
    mocks.api.updateConfig.mockReturnValueOnce(pending.promise)
    const port = wrapper.get('[data-testid="local-port"]')
    await port.setValue('TEST_PORT_B')
    expect(port.attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="local-port"]').attributes('disabled')).toBeDefined()
    await port.trigger('change')
    expect(mocks.api.updateConfig).toHaveBeenCalledTimes(1)
    pending.resolve({ swd_clock: '4000000' })
    await flushPromises()
    expect(port.attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="local-port"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.get('[data-testid="local-auto-save"]').text()).toContain('已自动保存')
    wrapper.unmount()
  })

  it('restores and automatically saves the AXF/ELF path without MAP controls', async () => {
    const history = [{
      text: 'help',
      mode: 'text',
      lineEnding: '\r',
      timestamp: 123,
    }]
    mocks.loadDesktopSettings.mockReturnValue({
      version: 1,
      symbolPath: 'C:\\saved\\app.axf',
      rttAddress: '0x20000010',
      transmitMode: 'text',
      lineEnding: '',
      sendHistory: history,
    })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    expect(wrapper.get<HTMLInputElement>('[data-testid="symbol-path"]').element.value)
      .toBe('C:\\saved\\app.axf')
    expect(wrapper.find('[data-testid="map-path"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="browse-map"]').exists()).toBe(false)

    mocks.api.parseAxf.mockResolvedValueOnce({ loaded: true, axf_path: 'D:\\build\\next.elf' })
    mocks.pickSymbolFile.mockResolvedValueOnce('D:\\build\\next.elf')
    await wrapper.get('[data-testid="browse-symbol"]').trigger('click')
    await flushPromises()
    expect(wrapper.get<HTMLInputElement>('[data-testid="symbol-path"]').element.value)
      .toBe('D:\\build\\next.elf')

    expect(mocks.saveDesktopSettings).toHaveBeenCalledWith(
      window.localStorage,
      expect.objectContaining({
        symbolPath: 'D:\\build\\next.elf',
        rttAddress: '',
        sendHistory: history,
      }),
    )
    expect(wrapper.find('[data-testid="save-files"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="files-auto-save"]').text()).toContain('自动保存')
  })

  it('parses the saved AXF path when a device is connected', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'halted' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    expect(wrapper.get('[data-testid="parse-symbols"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="parse-symbols"]').trigger('click')
    await flushPromises()

    expect(mocks.api.parseAxf).toHaveBeenCalledWith('C:\\saved\\app.axf', undefined, true, undefined)
    expect(mocks.refreshSymbolCatalog).toHaveBeenCalledWith()
    expect(mocks.toastSuccess).toHaveBeenCalledWith(expect.stringContaining('3'))
  })

  it('disables symbol source controls and ignores a parse after the path changes', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'halted' })
    const pending = deferred<{
      loaded: boolean
      axf_path: string
      variable_count: number
    }>()
    mocks.api.parseAxf.mockReturnValueOnce(pending.promise)
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    await wrapper.get('[data-testid="parse-symbols"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-testid="symbol-path"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="browse-symbol"]').attributes('disabled')).toBeDefined()

    wrapper.findComponent({ name: 'FileSourcesPanel' }).vm.$emit(
      'update:symbolPath',
      'D:\\build\\next.axf',
    )
    await nextTick()
    pending.resolve({
      loaded: true,
      axf_path: 'C:\\saved\\app.axf',
      variable_count: 3,
    })
    await flushPromises()

    expect(mocks.api.findRtt).not.toHaveBeenCalled()
    expect(mocks.refreshSymbolCatalog).not.toHaveBeenCalled()
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    expect(mocks.toastError).not.toHaveBeenCalledWith(expect.stringContaining('AXF'))
    expect(wrapper.get<HTMLInputElement>('[data-testid="symbol-path"]').element.value)
      .toBe('D:\\build\\next.axf')
  })

  it('replaces the persisted RTT address when automatic lookup succeeds', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'halted' })
    mocks.loadDesktopSettings.mockReturnValue({
      version: 1,
      symbolPath: 'C:\\saved\\app.axf',
      rttAddress: '0x20000010',
      transmitMode: 'text',
      lineEnding: '',
      sendHistory: [],
    })
    mocks.api.findRtt.mockResolvedValueOnce({
      found: true,
      addr: '0x20001A40',
      source: 'binary:app.axf',
    })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    await wrapper.get('[data-testid="parse-symbols"]').trigger('click')
    await flushPromises()

    expect(mocks.api.findRtt).toHaveBeenCalledWith('C:\\saved\\app.axf')
    expect(mocks.saveDesktopSettings).toHaveBeenLastCalledWith(
      window.localStorage,
      expect.objectContaining({ rttAddress: '0x20001A40' }),
    )
  })

  it('shows the browser-selected AXF name while parsing the backend cache path', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'halted' })
    const selected = new File(['ELF'], 'browser.axf', { type: 'application/octet-stream' })
    mocks.pickSymbolFile.mockResolvedValueOnce(selected)
    mocks.api.uploadFileSource.mockResolvedValueOnce({
      path: 'C:\\Users\\test\\.mklink\\uploads\\file-sources\\uploaded.axf',
    })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    mocks.api.parseAxf.mockResolvedValueOnce({
      loaded: true,
      axf_path: 'C:\\Users\\test\\.mklink\\uploads\\file-sources\\uploaded.axf',
      variable_count: 3,
      elf_backend: 'builtin',
      builtin_elf_version: '0.32',
    })
    await wrapper.get('[data-testid="browse-symbol"]').trigger('click')
    await flushPromises()

    expect(mocks.api.uploadFileSource).toHaveBeenCalledWith('symbol', selected, false)
    expect(wrapper.get<HTMLInputElement>('[data-testid="symbol-path"]').element.value)
      .toBe('browser.axf')
    expect(wrapper.get('[data-testid="symbol-path-validation"]').text()).toContain('文件快照')

    expect(mocks.api.trackUploadedSymbol).toHaveBeenCalledOnce()
    expect(mocks.api.parseAxf).toHaveBeenCalledOnce()
    expect(mocks.api.parseAxf).toHaveBeenCalledWith(
      'C:\\Users\\test\\.mklink\\uploads\\file-sources\\uploaded.axf',
      undefined, true, 'browser.axf',
    )
  })

  it('follows a dashboard selection while mounted and reconnects using the same real path', async () => {
    const wrapper = await mountView({ section: 'files' })
    const path = 'D:/rebuild/customer.elf'
    mocks.loadDesktopSettings.mockReturnValue({ symbolPath: path, symbolDisplayPath: 'new.elf', rttAddress: '' })
    window.dispatchEvent(new CustomEvent('mklink:desktop-settings-changed'))
    await nextTick()
    expect(wrapper.get<HTMLInputElement>('[data-testid=symbol-path]').element.value).toBe('new.elf')
    await wrapper.get('[data-testid=config-section-local]').trigger('click')
    await wrapper.get('[data-testid=connect-local]').trigger('click')
    expect(mocks.api.connectDevice).toHaveBeenCalledWith(expect.objectContaining({ axf: path }))
    wrapper.unmount()
  })

  it('publishes only successfully loaded selections, including history and Enter', async () => {
    const storage = new Map<string, string>()
    vi.stubGlobal('localStorage', { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => storage.set(key, value) })
    const wrapper = await mountView({ section: 'files' })
    const path = 'E:/project/app.axf'
    const input = wrapper.get<HTMLInputElement>('[data-testid=symbol-path]')
    mocks.pickSymbolFile.mockResolvedValueOnce('E:/broken.axf')
    mocks.api.parseAxf.mockRejectedValueOnce(new Error('busy'))
    await wrapper.get('[data-testid=browse-symbol]').trigger('click')
    await flushPromises()
    expect(input.element.value).toBe('C:\\saved\\app.axf')
    expect(mocks.saveDesktopSettings).not.toHaveBeenCalled()
    await input.setValue(path)
    expect(mocks.saveDesktopSettings).not.toHaveBeenCalled()
    mocks.api.parseAxf.mockResolvedValueOnce({ loaded: true, axf_path: path })
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(mocks.saveDesktopSettings).toHaveBeenCalledWith(window.localStorage, expect.objectContaining({ symbolPath: path }))
    await input.trigger('click')
    await wrapper.get('[data-history-path]').trigger('click')
    await flushPromises()
    expect(mocks.api.parseAxf).toHaveBeenCalledTimes(3)
    wrapper.unmount()
    vi.unstubAllGlobals()
  })

  it('shows the active builtin symbol parser', async () => {
    mocks.deviceStatus.axf = {
      loaded: true,
      axf_path: 'C:\\saved\\app.axf',
      variable_count: 3,
      elf_backend: 'builtin',
      builtin_elf_version: '0.32',
    }
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')
    expect(wrapper.get('[data-testid="symbol-parser-backend"]').text())
      .toBe('内置 pyelftools 0.32')
  })

  it('reports a catalog refresh failure separately from successful AXF parsing', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'halted' })
    mocks.refreshSymbolCatalog.mockRejectedValueOnce(new Error('catalog unavailable'))
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    await wrapper.get('[data-testid="parse-symbols"]').trigger('click')
    await flushPromises()

    expect(mocks.api.parseAxf).toHaveBeenCalledWith('C:\\saved\\app.axf', undefined, true, undefined)
    expect(mocks.toastError).toHaveBeenCalledWith(expect.stringMatching(/符号目录刷新失败.*catalog unavailable/))
    expect(mocks.toastError).not.toHaveBeenCalledWith(expect.stringContaining('AXF 解析失败'))
  })

  it('rejects a parse response that still reports another active AXF', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'halted' })
    mocks.api.parseAxf.mockResolvedValueOnce({
      loaded: true,
      axf_path: 'C:\\old\\firmware.axf',
      variable_count: 801,
    })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-files"]').trigger('click')

    await wrapper.get('[data-testid="parse-symbols"]').trigger('click')
    await flushPromises()

    expect(mocks.refreshSymbolCatalog).not.toHaveBeenCalled()
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    expect(mocks.toastError).toHaveBeenCalledWith(expect.stringContaining('C:\\old\\firmware.axf'))
  })

  it('shows inline path validation and does not let an invalid symbol path block connection', async () => {
    mocks.loadDesktopSettings.mockReturnValueOnce({
      version: 1,
      symbolPath: 'C:\\saved\\app.txt',
      rttAddress: '',
      transmitMode: 'text',
      lineEnding: '',
      sendHistory: [],
    })
    Object.assign(mocks.deviceStatus, { connected: false, state: 'disconnected' })
    const wrapper = await mountView()

    await wrapper.get('[data-testid="connect-local"]').trigger('click')
    expect(mocks.api.connectDevice).toHaveBeenCalledWith({
      restore_last: true,
      axf: undefined,
    })

    await wrapper.get('[data-testid="config-section-files"]').trigger('click')
    expect(wrapper.get('[data-testid="symbol-path-validation"]').text()).toContain('.axf')
    expect(wrapper.find('[data-testid="map-path-validation"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="parse-symbols"]').attributes('disabled')).toBeDefined()
  })

  it('places backend management last and removes the legacy remote connector', async () => {
    sharedRuntime.value = true
    const wrapper = await mountView()
    expect(wrapper.findAll('[data-testid="config-section"]').map(item => item.text())).toEqual([
      '本地设备', '文件来源', '固件升级', '后台设置',
    ])
    expect(wrapper.find('[data-testid="probe-alias"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="config-section-remote"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('keeps firmware update as a separate sidebar section alongside local settings', async () => {
    const wrapper = await mountView()
    const sections = wrapper.findAll('[data-testid="config-section"]')

    expect(sections.map(section => section.text())).toEqual([
      '本地设备', '文件来源', '固件升级',
    ])
    expect(wrapper.find('[data-testid="firmware-upgrade-panel"]').exists()).toBe(false)

    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.vm.$route.query.section).toBe('firmware')
    expect(wrapper.get('[data-testid="config-section-firmware"]').attributes('aria-current')).toBe('page')
    expect(wrapper.get('[data-testid="firmware-upgrade-panel"]').text()).toContain('固件升级')
    expect(wrapper.find('[data-testid="launch-server"]').exists()).toBe(false)
  })

  it('keeps the firmware upgrade in its dedicated section without the legacy warning', async () => {
    mocks.api.probeFirmwareCheck.mockResolvedValue({
      status: 'upgrade_required',
      instructions: 'upgrade',
      firmware_dir: 'C:\\firmware',
      recommended_uf2: null,
      all_uf2s: [],
    })

    const wrapper = await mountView()

    expect(wrapper.find('[data-testid="firmware-warning"]').exists()).toBe(false)
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    expect(wrapper.get('[data-testid="firmware-upgrade-panel"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="upgrade-firmware"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="upgrade-firmware"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    expect(mocks.api.upgradeProbeFirmware).toHaveBeenCalledWith(true, undefined)
  })

  it('shows pending firmware checks and suppresses duplicate checks and upgrades', async () => {
    const pending = deferred<any>()
    mocks.api.probeFirmwareCheck.mockReturnValueOnce(pending.promise)
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="check-firmware"]').trigger('click')
    expect(wrapper.get('[data-testid="firmware-check-status"]').text()).toContain('正在识别')
    expect(wrapper.get('[data-testid="check-firmware"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="upgrade-firmware"]').attributes('disabled')).toBeDefined()
    pending.resolve({ status: 'ok', current_version: 'V4.7.1' })
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-check-status"]').text()).toContain('满足要求')
    expect(wrapper.get('[data-testid="check-firmware"]').attributes('disabled')).toBeUndefined()
    expect(mocks.api.probeFirmwareCheck).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it.each(['http', 'skipped'])('shows firmware check failures instead of silently swallowing them (%s)', async failure => {
    if (failure === 'http') mocks.api.probeFirmwareCheck.mockRejectedValueOnce(new Error('Probe unavailable'))
    else mocks.api.probeFirmwareCheck.mockResolvedValueOnce({ status: 'skipped', error: 'Probe unavailable' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="check-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-check-status"]').text()).toContain('Probe unavailable')
    expect(mocks.toastError).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('identifies fallback firmware metadata when an installed build is newer', async () => {
    mocks.api.probeFirmwareCheck.mockResolvedValueOnce({
      status: 'ok', current_version: 'V4.7.3', installed_newer: true,
      recommended_uf2: { version: 'V4.7.2', catalog_source: 'bundled' },
    })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="check-firmware"]').trigger('click')
    await flushPromises()
    const text = wrapper.get('[data-testid="firmware-check-status"]').text()
    expect(text).toContain('本地目录版本：V4.7.2')
    expect(text).toContain('尚未从云端确认')
    expect(text).not.toContain('可用固件')
    wrapper.unmount()
  })

  it('uses an explicit local selection for firmware actions without connecting the target', async () => {
    sharedRuntime.value = true
    const wrapper = await mountView()
    await wrapper.get('[data-testid="local-port"]').setValue('TEST_PORT_B')
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="check-firmware"]').trigger('click')
    await flushPromises()
    expect(mocks.api.probeFirmwareCheck).toHaveBeenCalledWith('TEST_PORT_B')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    expect(mocks.api.upgradeProbeFirmware).toHaveBeenCalledWith(true, 'TEST_PORT_B')
    expect(mocks.api.connectDevice).not.toHaveBeenCalled()
    // Update verification belongs to the updater; never auto-select another
    // newly plugged probe in a follow-up check after the firmware reboot.
    expect(mocks.api.probeFirmwareCheck).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('shows the latest version and saves firmware after automatic update fails', async () => {
    Object.assign(mocks.deviceStatus, { connected: true, state: 'running' })
    mocks.api.upgradeProbeFirmware.mockResolvedValueOnce({
      status: 'manual_required',
      current_version: 'V3.3.6',
      latest_version: 'V3.3.7',
      firmware: 'MicroLink_V3.3.7.uf2',
      model: 'V3',
      family: 'microlink',
      download_available: true,
      message: '未检测到 Bootloader U 盘',
    })
    const blob = new Blob(['release-uf2'], { type: 'application/octet-stream' })
    mocks.api.downloadProbeFirmware.mockResolvedValueOnce({
      blob,
      filename: 'MicroLink_V3.3.7.uf2',
      version: 'V3.3.7',
      source: 'gitee',
      family: 'microlink',
    })
    const wrapper = await mountView()

    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="manual-firmware-download"]').text()).toContain('最新固件：V3.3.7')
    expect(wrapper.get('[data-testid="firmware-upgrade-status"]').text()).toContain('未检测到 Bootloader U 盘')
    expect(mocks.toastError).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="firmware-manual-steps"]').text()).toContain('按住升级按键')

    await wrapper.get('[data-testid="download-firmware"]').trigger('click')
    await flushPromises()

    expect(mocks.api.downloadProbeFirmware).toHaveBeenCalledWith('V3', 'microlink')
    expect(mocks.saveBlobFile).toHaveBeenCalledWith('MicroLink_V3.3.7.uf2', blob)
    expect(wrapper.get('[data-testid="firmware-download-status"]').text()).toContain('Gitee')
  })

  it('offers V2 RBL download and model-specific manual instructions', async () => {
    mocks.api.upgradeProbeFirmware.mockResolvedValueOnce({ status: 'manual_required', message: '请选择型号' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="firmware-model-choice"]').setValue('v2')
    expect(wrapper.get('[data-testid="firmware-manual-steps"]').text()).toContain('RBL')
    expect(wrapper.get('[data-testid="firmware-manual-steps"]').text()).not.toContain('按住升级按键')
    mocks.api.downloadProbeFirmware.mockResolvedValueOnce({ blob: new Blob(), filename: 'MicroLink_V2.9.0.rbl', source: 'github' })
    await wrapper.get('[data-testid="download-firmware"]').trigger('click')
    await flushPromises()
    expect(mocks.api.downloadProbeFirmware).toHaveBeenCalledWith('V2', 'microlink')
  })

  it('retains manual firmware download when no physical probe can be selected', async () => {
    mocks.api.upgradeProbeFirmware.mockRejectedValueOnce(new Error('未检测到下载器'))
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-upgrade-status"]').text()).toContain('未检测到下载器')
    await wrapper.get('[data-testid="firmware-model-choice"]').setValue('v2')
    await wrapper.get('[data-testid="download-firmware"]').trigger('click')
    await flushPromises()
    expect(mocks.api.downloadProbeFirmware).toHaveBeenCalledWith('V2', 'microlink')
    expect(mocks.api.upgradeProbeFirmware).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('offers explicit firmware model selection when an old probe cannot be identified', async () => {
    mocks.api.upgradeProbeFirmware.mockResolvedValueOnce({ status: 'manual_required', message: '暂时无法识别下载器' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="download-firmware"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="firmware-model-choice"]').setValue('hpm')
    expect(wrapper.get('[data-testid="download-firmware"]').attributes('disabled')).toBeUndefined()
    mocks.api.downloadProbeFirmware.mockResolvedValueOnce({ blob: new Blob(), filename: 'HPMLink_V4.6.0.uf2', source: 'github' })
    await wrapper.get('[data-testid="download-firmware"]').trigger('click')
    await flushPromises()
    expect(mocks.api.downloadProbeFirmware).toHaveBeenCalledWith('V4', 'hpmlink')
    expect(mocks.toastError).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('shows verified automatic update success without manual fallback', async () => {
    mocks.api.upgradeProbeFirmware.mockResolvedValueOnce({ status: 'updated', verified_version: 'V4.6.0' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-upgrade-status"]').text()).toContain('升级完成：V4.6.0')
    expect(wrapper.find('[data-testid="manual-firmware-download"]').exists()).toBe(false)
    expect(mocks.toastSuccess).toHaveBeenCalled()
    expect(mocks.toastError).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('allows checking and reinstalling an unconfirmed same-version repair', async () => {
    mocks.api.probeFirmwareCheck.mockResolvedValue({
      status: 'revision_unknown', current_version: 'V4.7.0', current_build_id: null,
      recommended_uf2: { build_id: '2026-10-24T23:23:05' }, all_uf2s: [], instructions: '',
    })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="check-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-revision-unknown"]').text()).toContain('尚未确认')
    expect(wrapper.get('[data-testid="firmware-recommended-build"]').text()).toContain('2026-10-24T23:23:05')
    expect(wrapper.get('[data-testid="upgrade-firmware"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('does not offer a manual downgrade when the installed build is newer', async () => {
    mocks.api.upgradeProbeFirmware.mockResolvedValueOnce({ status: 'downgrade_blocked', message: '当前构建更新，已阻止降级。' })
    const wrapper = await mountView()
    await wrapper.get('[data-testid="config-section-firmware"]').trigger('click')
    await wrapper.get('[data-testid="upgrade-firmware"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="firmware-upgrade-status"]').text()).toContain('已阻止降级')
    expect(wrapper.find('[data-testid="manual-firmware-download"]').exists()).toBe(false)
    expect(mocks.toastSuccess).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

it('keeps embedded configuration sections independent of the dashboard route and each other', async () => {
  const files = await mountView({ embedded: true, section: 'files' })
  const firmware = await mountView({ embedded: true, section: 'firmware' })
  await files.get('[data-testid="config-section-local"]').trigger('click')
  await flushPromises()
  expect(files.vm.$route.fullPath).toBe('/config')
  expect(firmware.get('[data-testid="config-section-firmware"]').classes()).toContain('active')
  await files.vm.$router.replace('/config?section=firmware'); await flushPromises()
  expect(files.get('[data-testid="config-section-local"]').classes()).toContain('active')
  files.unmount(); firmware.unmount()
})
