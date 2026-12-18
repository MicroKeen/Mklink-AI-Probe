import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, defineComponent } from 'vue'
import SuperWatchTab from './SuperWatchTab.vue'
import SymbolVariablePanel from './SymbolVariablePanel.vue'
import WaveformViewer from './WaveformViewer.vue'
import { DESKTOP_SETTINGS_STORAGE_KEY } from '../../lib/desktopSettings'
import { flushWatchProfile, useWatchProfile } from '../../composables/useWatchProfile'
import { display, resetDisplay, useDisplayLayout } from '../../composables/useDisplayLayout'

describe('SuperWatchTab', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ profile: 'medium' }) })))
  })
  afterEach(() => vi.unstubAllGlobals())
  it('edits the same mixed group from both catalogs without a loaded AXF', async () => {
    const items = new Set(['gain'])
    const edits: string[] = []
    vi.mocked(fetch).mockImplementation(async (input, init) => {
      const url = String(input)
      const rows = () => [...items].map(name => ({name,source:name === 'GPIO.IDR' ? 'peripheral' : 'symbol'}))
      let data: object = {}
      if (url.endsWith('/items')) data = {items: rows(), peripheral_revision: 3}
      if (url.endsWith('/peripherals')) data = {selection: {target:'F103',pack:'test',svd:'F103.svd'}, items:[{name:'GPIO.IDR'}], revision:3}
      if (url.endsWith('/add') || url.endsWith('/remove')) {
        const {name, peripheral_revision} = JSON.parse(String(init?.body))
        expect(peripheral_revision).toBe(name === 'GPIO.IDR' ? 3 : undefined)
        if (url.endsWith('/add')) items.add(name)
        else items.delete(name)
        edits.push(name)
        data = {item: {name}}
      }
      return {ok:true, json: async () => data} as Response
    })
    const panel = mount(SuperWatchTab, {props:{deviceConnected:true,symbolLoaded:false}, global:{stubs:{WaveformViewer:true}}})
    try {
      await flushPromises()
      const group = panel.get('.selected-groups').element
      await panel.vm.execute('superwatch.catalog.set', {source:'peripherals'})
      await panel.get('[data-testid="peripheral-GPIO.IDR"]').setValue(true)
      await flushPromises()
      expect(panel.findAll('.selected-groups')).toHaveLength(1)
      expect(panel.get('.selected-groups').text()).toContain('GPIO.IDR')
      await panel.get('.action-name[title="gain"]').trigger('click')
      await panel.get('[data-testid="selected-remove-gain"]').trigger('click')
      await flushPromises()
      await panel.vm.execute('superwatch.catalog.set', {source:'variables'})
      expect(panel.get('.selected-groups').element).toBe(group)
      await panel.get('.action-name[title="GPIO.IDR"]').trigger('click')
      await panel.get('[data-testid="selected-remove-GPIO.IDR"]').trigger('click')
      await flushPromises()
      expect(edits).toEqual(['GPIO.IDR','gain','GPIO.IDR'])
      expect(items.size).toBe(0)
    } finally { panel.unmount() }
  })
  it('loads and saves shared AXF display settings only on an explicit panel operation', async () => {
    const profile = useWatchProfile(), previous = profile.profile.value
    const saved = { path: 'target.axf.superwatch.json', available: true, error: '', missing: [],
      viewer: { revision: 'viewer-1', viewer: {} }, layout: { revision: 'layout-1', layout: { source: 'peripherals', panelWidth: 480, hidden: ['gain'] } } }
    const loadProfile = vi.fn()
    const Wave = defineComponent({ setup(_, { expose }) { expose({ loadProfile, exportProfile: () => ({ interval: .02 }) }); return () => null } })
    vi.mocked(fetch).mockImplementation(async (_url, options) => {
      const body = options?.body ? JSON.parse(String(options.body)) : null
      return { ok: true, json: async () => body ? { revision: 'saved-2', [body.section]: body.value } : saved } as Response
    })
    const wrapper = mount(SuperWatchTab, { props: { deviceConnected: false, panelId: 'profile_test' }, global: { stubs: { SymbolVariablePanel: true, PeripheralWatchPanel: true, WaveformViewer: Wave } } })
    try {
      await flushPromises()
      expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'PUT')).toBe(false)
      await wrapper.vm.execute('superwatch.profile.load', {})
      expect(wrapper.vm.read().panelWidth).toBe(480)
      expect(loadProfile).toHaveBeenCalledWith({}, saved.path)
      await wrapper.vm.execute('superwatch.width', { width: 400 })
      await wrapper.vm.execute('superwatch.profile.save', {})
      expect(vi.mocked(fetch).mock.calls.filter(([, options]) => options?.method === 'PUT').map(([, options]) => JSON.parse(String(options?.body)).section)).toEqual(['viewer', 'layout'])
      expect(profile.profile.value?.layout.layout.panelWidth).toBe(400)
    } finally { wrapper.unmount(); profile.profile.value = previous }
  })

  it('keeps workbench layout independent of the shared AXF profile', async () => {
    const profile = useWatchProfile()
    const previous = profile.profile.value
    profile.profile.value = { path: 'target.axf.superwatch.json', error: '', missing: [],
      viewer: { revision: 'viewer-1', viewer: {} },
      layout: { revision: 'layout-1', layout: { source: 'peripherals', panelWidth: 480, hidden: ['gain'] } } }
    const wrappers = ['left', 'right'].map(panelId => mount(SuperWatchTab, {
      props: { deviceConnected: false, panelId },
      global: { stubs: { SymbolVariablePanel: true, PeripheralWatchPanel: true, WaveformViewer: true } },
    }))
    try {
      await flushPromises()
      expect(wrappers[0]!.vm.read()).toMatchObject({ source: 'variables', hidden: [] })
      expect(wrappers.every(wrapper => !wrapper.find('.profile-status').exists())).toBe(true)
      await wrappers[0]!.vm.execute('superwatch.catalog.set', { source: 'peripherals' })
      expect(wrappers[1]!.vm.read().source).toBe('variables')
      await new Promise(resolve => setTimeout(resolve, 300))
      expect(vi.mocked(fetch).mock.calls.some(([, options]) => options?.method === 'PUT')).toBe(false)
    } finally {
      wrappers.forEach(wrapper => wrapper.unmount())
      profile.profile.value = previous
    }
  })
  it('ignores obsolete hidden-pane preferences while retaining the useful layout settings', async () => {
    vi.stubGlobal('localStorage', { getItem: (key: string) => key === DESKTOP_SETTINGS_STORAGE_KEY + '.superwatch-layout'
      ? JSON.stringify({ panelWidth: 420, hideSettings: true, hideCatalog: true }) : null, setItem: vi.fn() })
    const wrapper = mount(SuperWatchTab, {
      props: { deviceConnected: false },
      global: { stubs: { SymbolVariablePanel: true, PeripheralWatchPanel: true, WaveformViewer: { template: '<div><slot name="actions" /></div>' } } },
    })
    expect(wrapper.get('.superwatch-workspace').classes()).not.toContain('compact')
    expect(wrapper.get('.superwatch-workspace').classes()).not.toContain('catalog-hidden')
    expect(wrapper.get('.superwatch-workspace').attributes('style')).toContain('420px')
    expect(wrapper.get('.workspace-actions').findAll('button')).toHaveLength(2)
    wrapper.get('[data-testid=arrange-waveforms]').element.dispatchEvent(new Event('click'))
    expect(wrapper.emitted('arrange')).toHaveLength(1)
    expect(wrapper.find('#superwatch-speed').exists()).toBe(false)
    wrapper.unmount()
  })
  it('resets unvisited catalogs across reloads and lets each panel resize independently afterwards', async () => {
    const key = DESKTOP_SETTINGS_STORAGE_KEY + '.superwatch-layout'
    const settings = { source: 'peripherals', hidden: ['gain'] }
    const storage = new Map([key, key + '.embedded'].map(k => [k, JSON.stringify({ ...settings, panelWidth: 480 })]))
    vi.stubGlobal('localStorage', { getItem: (k: string) => storage.get(k) ?? null, setItem: (k: string, value: string) => storage.set(k, value) })
    const shell = () => mount(defineComponent({ setup() { useDisplayLayout(); return () => null } }))
    const open = (panelId?: string) => mount(SuperWatchTab, { props: { deviceConnected: false, panelId },
      global: { stubs: { SymbolVariablePanel: true, PeripheralWatchPanel: true, WaveformViewer: true } } })
    const previous = { ...display }
    let app = shell()
    resetDisplay()
    let main = open()
    let embedded = open('embedded')
    try {
      await nextTick()
      expect(main.get('.workspace-resizer').attributes('aria-valuenow')).toBe('340')
      expect(main.vm.read()).toMatchObject({ ...settings, panelWidth: 340 })
      expect(embedded.vm.read()).toMatchObject({ ...settings, panelWidth: 340 })
      await embedded.get('.workspace-resizer').trigger('keydown', { key: 'ArrowRight' })
      await embedded.get('[data-testid=toggle-signals]').trigger('click')
      expect(embedded.vm.read().view.catalogPin).toBe('closed')
      main.unmount()
      embedded.unmount()
      app.unmount()
      Object.assign(display, previous)
      app = shell()
      main = open()
      embedded = open('embedded')
      expect(embedded.vm.read()).toMatchObject({ ...settings, panelWidth: 380 })
      expect(main.vm.read().panelWidth).toBe(340)
      await embedded.get('[data-testid=toggle-signals]').trigger('click')
      resetDisplay()
      await nextTick()
      expect(embedded.vm.read().view).toMatchObject({ ...settings, panelWidth: 340, catalogPin: 'auto' })
    } finally { main.unmount(); embedded.unmount(); app.unmount(); Object.assign(display, previous) }
  })
  it('keeps the reset width through AXF loading without saving it into the profile', async () => {
    const { profile } = useWatchProfile()
    const previous = { ...display }, previousProfile = profile.value
    const saved = { panelWidth: 495, source: 'peripherals', hidden: ['gain'] }
    const axf = { path: 'target.axf.superwatch.json', error: '', missing: [], viewer: { revision: 'v1', viewer: {} },
      layout: { revision: 'l1', layout: saved } }
    const writes: object[] = []
    vi.mocked(fetch).mockImplementation(async (_, options) => {
      if (options?.method !== 'PUT') return { ok: true, json: async () => axf } as Response
      const { value } = JSON.parse(String(options.body))
      writes.push(value)
      return { ok: true, json: async () => ({ revision: 'saved-' + writes.length, layout: value }) } as Response
    })
    resetDisplay()
    const wrapper = mount(SuperWatchTab, { props: { deviceConnected: false },
      global: { stubs: { SymbolVariablePanel: true, PeripheralWatchPanel: true, WaveformViewer: true } } })
    try {
      await flushPromises()
      expect(wrapper.vm.read()).toMatchObject({ ...saved, panelWidth: 340 })
      resetDisplay()
      await nextTick()
      expect(wrapper.vm.read()).toMatchObject({ ...saved, panelWidth: 340 })
      await flushWatchProfile()
      expect(writes).toEqual([])
      await wrapper.vm.execute('superwatch.catalog.set', { source: 'variables' })
      await flushWatchProfile()
      expect(writes).toEqual([{ ...saved, source: 'variables' }])
      expect(wrapper.vm.read().panelWidth).toBe(340)
      await wrapper.vm.execute('superwatch.width', { width: 415 })
      await flushWatchProfile()
      expect(writes[1]).toEqual({ ...saved, source: 'variables', panelWidth: 415 })
      expect(wrapper.vm.read().panelWidth).toBe(415)
    } finally { wrapper.unmount(); Object.assign(display, previous); profile.value = previousProfile }
  })
  it('uses the Dashboard clock without its own polling or setter', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async (_url: unknown) => ({ ok: true, json: async () => ({}) }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SuperWatchTab, {
      props: { deviceConnected: true },
      global: { stubs: { SymbolVariablePanel: true, PeripheralWatchPanel: true, WaveformViewer: true } },
    })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(3000)
    expect(wrapper.find('[data-testid="superwatch-speed"]').exists()).toBe(false)
    expect(fetchMock.mock.calls.some(call => String(call[0]).includes('debug-speed'))).toBe(false)
    wrapper.unmount()
    vi.useRealTimers()
  })
  it('shares waveform values and channel visibility between both workspace panes', async () => {
    const wrapper = mount(SuperWatchTab, {
      props: { deviceConnected: true },
      global: {
        stubs: {
          PeripheralWatchPanel: true,
          SymbolVariablePanel: {
            name: 'SymbolVariablePanel',
            emits: ['visibility-change', 'selection-removed', 'snapshot-change'],
            props: ['deviceConnected', 'latestValues', 'hiddenChannels'],
            template: '<aside class="variable-panel-stub" />',
          },
          WaveformViewer: {
            name: 'WaveformViewer',
            emits: ['latest-values', 'visibility-change'],
            props: ['mode', 'deviceConnected', 'hiddenChannels', 'arraySnapshotPath'],
            template: '<main class="waveform-stub" />',
          },
        },
      },
    })

    expect(wrapper.get('.superwatch-workspace').exists()).toBe(true)
    wrapper.findComponent(WaveformViewer).vm.$emit('latest-values', { gain: 1.25 })
    await nextTick()

    expect(wrapper.findComponent(SymbolVariablePanel).props('latestValues')).toEqual({ gain: 1.25 })

    wrapper.findComponent(SymbolVariablePanel).vm.$emit('visibility-change', 'gain', false)
    await nextTick()
    expect(wrapper.findComponent(SymbolVariablePanel).props('hiddenChannels')).toEqual(new Set(['gain']))
    expect(wrapper.findComponent(WaveformViewer).props('hiddenChannels')).toEqual(new Set(['gain']))
    wrapper.findComponent(WaveformViewer).vm.$emit('visibility-change', 'gain', true)
    await nextTick()
    expect(wrapper.findComponent(SymbolVariablePanel).props('hiddenChannels')).toEqual(new Set())
    wrapper.findComponent(WaveformViewer).vm.$emit('visibility-change', 'gain', false)
    await nextTick()
    expect(wrapper.findComponent(SymbolVariablePanel).props('hiddenChannels')).toEqual(new Set(['gain']))
    expect(wrapper.findComponent(WaveformViewer).props('arraySnapshotPath')).toBe(null)
    wrapper.findComponent(SymbolVariablePanel).vm.$emit('snapshot-change', 'samples')
    await nextTick()
    expect(wrapper.findComponent(WaveformViewer).props('arraySnapshotPath')).toBe('samples')

    wrapper.findComponent(SymbolVariablePanel).vm.$emit('selection-removed', 'gain')
    await nextTick()
    expect(wrapper.findComponent(SymbolVariablePanel).props('hiddenChannels')).toEqual(new Set())
    expect(wrapper.findComponent(WaveformViewer).props('hiddenChannels')).toEqual(new Set())
  })
})

it('keeps the signal catalog and viewer mounted while folded and surfaces symbol errors', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const wrapper = mount(SuperWatchTab, {
    props: { deviceConnected:true, symbolError:'Missing test symbols' },
    global: { stubs: { SymbolVariablePanel:true, PeripheralWatchPanel:true, WaveformViewer:true } },
  })
  try {
    const pane = wrapper.get('.watch-catalog-pane').element
    const viewer = wrapper.get('waveform-viewer-stub').element
    const button = wrapper.get('[data-testid=toggle-signals]')
    await button.trigger('click')
    expect(button.attributes('aria-expanded')).toBe('false')
    expect(wrapper.get('.symbol-warning').text()).toContain('Missing test symbols')
    await button.trigger('click')
    expect(button.attributes('aria-expanded')).toBe('true')
    expect(wrapper.get('.watch-catalog-pane').element).toBe(pane)
    expect(wrapper.get('waveform-viewer-stub').element).toBe(viewer)
  } finally { wrapper.unmount(); vi.unstubAllGlobals() }
})
