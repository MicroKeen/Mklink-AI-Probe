vi.mock('./SelectedSignals.vue', () => ({ default: { props: ['paths', 'expandedPath'], emits: ['actions'], template:
  `<div><div v-for="path in paths" :key="path"><button :aria-label="'变量操作 '+path" :aria-expanded="expandedPath===path" @click="$emit('actions',path)">{{path}}</button><slot v-if="expandedPath===path" name="actions" :path="path" /></div></div>` } }))
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref, shallowRef } from 'vue'

const mocks = vi.hoisted(() => ({
  ensureLoaded: vi.fn(),
  refreshStatus: vi.fn(),
  generation: null as any,
  reparse: vi.fn(),
  applyCLayout: vi.fn(),
  writeSymbol: vi.fn(),
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
  toastInfo: vi.fn(),
  stale: { value: false },
  items: null as any,
  containers: null as any,
  browseRoots: null as any,
  browseChildren: null as any,
  browseLoading: null as any,
  loadBrowseChildren: vi.fn(),
  searchSymbols: vi.fn(),
  applyingLayout: { value: false },
  error: { value: null as string | null },
}))

const catalogItems = [
  {
    path: 'controller.enabled', address: 0x20000028, type_name: 'bool',
    scalar_kind: 'bool', size: 1, writable: true, enum_values: {}, parent_path: 'controller',
  },
  {
    path: 'controller.target', address: 0x20000024, type_name: 'float',
    scalar_kind: 'float', size: 4, writable: true, enum_values: {}, parent_path: 'controller',
  },
  {
    path: 'gain', address: 0x20000020, type_name: 'float',
    scalar_kind: 'float', size: 4, writable: true, enum_values: {}, parent_path: null,
  },
]

const catalogContainers = [{
  path: 'data_save', address: 0x20000648, type_name: 'DATASAVE_TYPEDEF',
  size: 32, reason: 'unsupported_layout',
}]

function browseLeaf(descriptor: typeof catalogItems[number]) {
  return {
    key: descriptor.path,
    path: descriptor.path,
    label: descriptor.path.split('.').at(-1)!,
    kind: 'leaf',
    type_name: descriptor.type_name,
    size: descriptor.size,
    address: descriptor.address,
    descriptor,
    container: null,
    child_count: null,
    range_start: null,
    range_end: null,
  }
}

const defaultBrowseRoots = [
  {
    key: 'controller', path: 'controller', label: 'controller', kind: 'branch',
    type_name: 'Controller', size: 8, address: 0x20000024,
    descriptor: null, container: null, child_count: 2, range_start: null, range_end: null,
  },
  browseLeaf(catalogItems[2]),
  {
    key: 'data_save', path: 'data_save', label: 'data_save', kind: 'container',
    type_name: 'DATASAVE_TYPEDEF', size: 32, address: 0x20000648,
    descriptor: null, container: catalogContainers[0], child_count: null,
    range_start: null, range_end: null,
  },
]

vi.mock('../../composables/useSymbolCatalog', () => ({
  useSymbolCatalog: () => ({
    items: mocks.items ??= shallowRef(catalogItems),
    containers: mocks.containers ??= shallowRef(catalogContainers),
    generation: mocks.generation ??= ref(1),
    stale: mocks.stale,
    truncatedRoots: shallowRef(['controller']),
    browseRoots: mocks.browseRoots ??= shallowRef(defaultBrowseRoots),
    browseChildren: mocks.browseChildren ??= shallowRef(new Map()),
    browseLoading: mocks.browseLoading ??= shallowRef(new Set()),
    loading: ref(false),
    reparsing: ref(false),
    applyingLayout: mocks.applyingLayout,
    error: mocks.error,
    ensureLoaded: mocks.ensureLoaded,
    refreshStatus: mocks.refreshStatus,
    reparse: mocks.reparse,
    applyCLayout: mocks.applyCLayout,
    writeSymbol: mocks.writeSymbol,
    loadBrowseChildren: mocks.loadBrowseChildren,
    searchSymbols: async (q: string) => ({ items: await mocks.searchSymbols(q), nextCursor: null }),
    resolveSymbol: async (path: string) => (await mocks.searchSymbols(path)).find((item: any) => item.path === path),
  }),
}))

vi.mock('../../composables/useToast', () => ({
  useToast: () => ({ error: mocks.toastError, success: mocks.toastSuccess, info: mocks.toastInfo }),
}))

import SymbolVariablePanel from './SymbolVariablePanel.vue'

function okJson(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })
}

function mockPinnedWorkspace(initial: string[] = []) {
  let pins = [...initial]
  let revision = 1
  let available = catalogItems
  let watches = ['gain']
  const payload = () => ({
    pins, revision: String(revision), generation: mocks.generation.value,
    entries: pins.map(path => ({ path, descriptor: available.find(item => item.path === path) ?? null })),
  })
  const fetch = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/pins')) {
      if (options?.method === 'PUT') {
        pins = JSON.parse(String(options.body)).pins
        revision += 1
      }
      return okJson(payload())
    }
    if (url.endsWith('/remove')) watches = watches.filter(path => path !== JSON.parse(String(options?.body)).name)
    if (url.endsWith('/add')) watches.push(JSON.parse(String(options?.body)).name)
    return okJson({ items: watches.map(name => ({ name })) })
  })
  vi.stubGlobal('fetch', fetch)
  return { fetch, pins: () => pins, setAvailable: (items: typeof catalogItems) => { available = items } }
}

describe('SymbolVariablePanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    const storage = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => storage.set(key, value),
    })
    mocks.generation ??= ref(1)
    mocks.generation.value = 1
    mocks.stale.value = false
    mocks.items ??= shallowRef(catalogItems)
    mocks.items.value = catalogItems
    mocks.containers ??= shallowRef(catalogContainers)
    mocks.containers.value = catalogContainers
    mocks.browseRoots ??= shallowRef(defaultBrowseRoots)
    mocks.browseRoots.value = defaultBrowseRoots
    mocks.browseChildren ??= shallowRef(new Map())
    mocks.browseChildren.value = new Map()
    mocks.browseLoading ??= shallowRef(new Set())
    mocks.browseLoading.value = new Set()
    mocks.applyingLayout.value = false
    mocks.ensureLoaded.mockResolvedValue(undefined)
    mocks.reparse.mockResolvedValue({ preserved: ['gain'], updated: [], removed: [] })
    mocks.writeSymbol.mockResolvedValue({ path: 'gain', generation: 1, value: 1.3, verified: false, acknowledged: true })
    mocks.applyCLayout.mockResolvedValue({
      layout: { leaf_count: 3 },
      rebind: { preserved: [], updated: [], removed: [] },
    })
    mocks.loadBrowseChildren.mockImplementation(async (node: { key: string }) => {
      const next = new Map(mocks.browseChildren.value)
      if (node.key === 'controller') {
        next.set('controller', catalogItems.slice(0, 2).map(browseLeaf))
      }
      mocks.browseChildren.value = next
    })
    mocks.searchSymbols.mockImplementation(async (query: string) => catalogItems.filter(item => (
      item.path.includes(query) || item.type_name.includes(query)
    )))
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okJson({ items: [{ name: 'gain' }] })))
  })

  it('exposes typed writes with truthful failures and independent view subsets', async () => {
    const server = mockPinnedWorkspace(['gain'])
    const first = mount(SymbolVariablePanel, { props: { panelId: 'left', deviceConnected: true, latestValues: {}, viewPaths: ['gain'] } })
    const second = mount(SymbolVariablePanel, { props: { panelId: 'right', deviceConnected: true, latestValues: {}, viewPaths: ['controller.target'] } })
    await flushPromises()
    expect(first.vm.read().visibleSelected).toEqual(['gain'])
    expect(second.vm.read().visibleSelected).toEqual([])
    const writesBefore = server.fetch.mock.calls.filter(([, init]) => init?.method).length
    first.vm.restore({ viewPaths: [], sections: { pinned: true } })
    expect(first.vm.read().visibleSelected).toEqual([])
    expect(first.vm.read().selected).toEqual(['gain'])
    expect(server.fetch.mock.calls.filter(([, init]) => init?.method)).toHaveLength(writesBefore)
    expect(await first.vm.execute('symbols.write', { path: 'gain', value: '1.3' })).toMatchObject({ acknowledgedValue: 1.3, sampled: false })
    expect(mocks.writeSymbol).toHaveBeenLastCalledWith('gain', 1.3, undefined)
    mocks.writeSymbol.mockRejectedValueOnce(new Error('write outcome unknown'))
    await expect(first.vm.execute('symbols.write', { path: 'gain', value: '2' })).rejects.toThrow('outcome unknown')
    expect(mocks.writeSymbol).toHaveBeenCalledTimes(2)
    mocks.stale.value = true
    await expect(first.vm.execute('symbols.write', { path: 'gain', value: '3' })).rejects.toThrow('not writable')
    expect(mocks.writeSymbol).toHaveBeenCalledTimes(2)
    first.unmount(); second.unmount()
  })

  it('propagates semantic selection failures without inventing a selected item', async () => {
    mockPinnedWorkspace()
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Device is busy' }), { status: 409 })))
    await expect(wrapper.vm.execute('symbols.select', { path: 'controller.target', selected: true })).rejects.toThrow('Device is busy')
    expect(wrapper.vm.read().selected).toEqual(['gain'])
    wrapper.unmount()
  })

  it('keeps standalone variable visibility local and round-trips it without changing acquisition', async () => {
    const server = mockPinnedWorkspace()
    const first = mount(SymbolVariablePanel, { props: { panelId: 'left', deviceConnected: true, latestValues: {} } })
    const second = mount(SymbolVariablePanel, { props: { panelId: 'right', deviceConnected: true, latestValues: {} } })
    await flushPromises()
    const before = server.fetch.mock.calls.filter(([, options]) => options?.method).length
    expect(await first.vm.execute('symbols.visibility.set', { path: 'gain', visible: false })).toMatchObject({ hidden: ['gain'], visibleSelected: [], selected: ['gain'] })
    expect(second.vm.read().visibleSelected).toEqual(['gain'])
    expect(first.vm.read().view.hidden).toEqual(['gain'])
    expect(first.get('[data-testid="visibility-gain"]').attributes('aria-label')).toContain('已选变量')
    await first.get('[data-testid="visibility-gain"]').trigger('click')
    expect(first.vm.read().visibleSelected).toEqual(['gain'])
    first.vm.restore({ hidden: ['gain'] })
    expect(first.vm.read().visibleSelected).toEqual([])
    expect(server.fetch.mock.calls.filter(([, options]) => options?.method)).toHaveLength(before)
    first.unmount(); second.unmount()
  })

  it('keeps thirty-two populated variable panel reports below the protocol budget', async () => {
    const descriptors = Array.from({ length: 200 }, (_, index) => ({ ...catalogItems[2], path: `control.axis_${index}.speed`, parent_path: null }))
    mocks.items.value = descriptors
    mocks.browseRoots.value = descriptors.map(browseLeaf)
    mocks.searchSymbols.mockImplementation(async (query: string) => descriptors.filter(item => item.path.includes(query)))
    const workspace = { version: 2, defaultGroup: 'main', groups: [{ id: 'main', name: 'Main', height: 200, collapsed: false }], panes: [{ id: 'main' }], signals: {} }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => okJson(url.endsWith('/workspace') ? { workspace, revision: '1' } : url.endsWith('/pins')
      ? { pins: descriptors.map(item => item.path), revision: '1', generation: 1, entries: descriptors.map(descriptor => ({ path: descriptor.path, descriptor })) }
      : { items: descriptors.map(item => ({ name: item.path })) })))
    const { default: Signals } = await vi.importActual<typeof import('./SelectedSignals.vue')>('./SelectedSignals.vue')
    const symbols = mount(SymbolVariablePanel, { props: { panelId: 'budget', deviceConnected: true, latestValues: {} } })
    const signals = mount(Signals, { props: { paths: descriptors.map(item => item.path), values: {} } })
    await flushPromises()
    const actions = [...symbols.vm.catalog(), ...signals.vm.catalog()]
    const state = { ...symbols.vm.read(), signals: signals.vm.read() }
    const report = { protocol: 'agent-frontend/1', session_id: 'session', page_id: 'page', title: 'Workbench', catalog: { panels: [] as any[] }, actions: {} as Record<string, any>, state: { revision: 1, value: { panels: [] as any[] } } }
    for (let panel = 0; panel < 32; panel++) {
      const id = `panel_${panel}`, ids = actions.map((action, index) => `${id}_${index}`)
      report.catalog.panels.push({ id, type: 'variables', title: `Variables ${panel}`, source: { signals: [] }, actions: actions.map((action, index) => ({ id: ids[index], name: action.name })) })
      report.state.value.panels.push({ id, state })
      actions.forEach((action, index) => { report.actions[ids[index]] = { name: action.name, panel_id: id, effect: action.effect, description: action.description, inputSchema: action.args } })
    }
    // Leave 256 KiB for the dashboard, layout and default SuperWatch surface.
    expect(new TextEncoder().encode(JSON.stringify(report)).byteLength).toBeLessThan(768 * 1024)
    expect(state.rowCount).toBe(200)
    expect(state.rows).toHaveLength(24)
    expect((await symbols.vm.execute('symbols.inspect', { offset: 100, limit: 100 })).rows).toHaveLength(100)
    symbols.unmount(); signals.unmount()
  })

  it('shows scalars immediately and keeps structured variables collapsed by default', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: { gain: 1.25 } },
    })
    await flushPromises()

    expect(mocks.ensureLoaded).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('controller')
    expect(wrapper.find('[data-testid="leaf-controller.target"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="branch-controller"]').text()).toContain('0 / 2')
    expect(wrapper.get('[data-testid="latest-gain"]').text()).toContain('1.25')
    expect(wrapper.text()).not.toContain('前 256 个')

    await wrapper.get('[data-testid="branch-controller"]').trigger('click')
    expect(wrapper.get('[data-testid="leaf-controller.target"]').exists()).toBe(true)
  })

  it('refreshes an existing query after reparse and exposes read-only bit fields', async () => {
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    await wrapper.get('input[placeholder]').setValue('controller')
    await flushPromises()
    const field = { ...catalogItems[0], path: 'controller.bits', writable: false,
      scalar_kind: 'unsigned', type_name: 'uint8_t', bit_offset: 1, bit_size: 2 }
    mocks.searchSymbols.mockResolvedValue([field])
    mocks.searchSymbols.mockClear()
    mocks.generation.value += 1
    await flushPromises()
    expect(mocks.searchSymbols).toHaveBeenCalledWith('controller')
    expect(wrapper.find('[data-testid="leaf-controller.bits"]').exists()).toBe(true)
    await wrapper.get('[data-testid="leaf-controller.bits"] button.variable-name').trigger('click')
    expect(wrapper.get('[data-testid="edit-controller.bits"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="edit-controller.bits"]').attributes('title')).toContain('位域只读')
    expect(wrapper.find('[data-testid="leaf-controller.target"]').exists()).toBe(false)
  })

  it('stars a single variable independently of sampling, filters and persists the favorite', async () => {
    const server = mockPinnedWorkspace()
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: { gain: 1.25 } } })
    await flushPromises()
    expect(wrapper.find('[data-testid="pin-selected"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="pinned-variables"]').exists()).toBe(false)
    await wrapper.get('[data-testid="pin-gain"]').trigger('click')
    await flushPromises()
    expect(server.pins()).toEqual(['gain'])
    await wrapper.get('[data-testid="variable-favorites"]').setValue(true)
    expect(wrapper.get('[data-testid="latest-gain"]').text()).toContain('1.25')
    await wrapper.get('[data-testid="toggle-gain"]').setValue(false)
    await flushPromises()
    await wrapper.get('[data-testid="selected-only"]').setValue(true)
    expect(wrapper.find('[data-testid="leaf-gain"]').exists()).toBe(false)
    expect(server.pins()).toEqual(['gain'])
    expect(server.fetch.mock.calls.some(([url]) => url.endsWith('/add'))).toBe(false)
    wrapper.unmount()
    const reopened = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    expect(reopened.get('[data-testid="pin-gain"]').attributes('aria-pressed')).toBe('true')
    expect((reopened.get('[data-testid="toggle-gain"]').element as HTMLInputElement).checked).toBe(false)
    reopened.unmount()
  })

  it('remembers independent section folds without changing shared watches or groups', async () => {
    const server = mockPinnedWorkspace(['gain'])
    const props = { deviceConnected: true, latestValues: {} }
    const wrapper = mount(SymbolVariablePanel, { props, attachTo: document.body })
    await flushPromises()
    for (const key of ['signals', 'all']) {
      await wrapper.get(`[data-testid="toggle-${key}-section"]`).trigger('click')
    }
    expect(wrapper.get('[data-testid="variable-search"]').isVisible()).toBe(false)
    wrapper.unmount()
    const reopened = mount(SymbolVariablePanel, { props, attachTo: document.body })
    await flushPromises()
    for (const key of ['signals', 'all']) {
      expect(reopened.get(`[data-testid="toggle-${key}-section"]`).attributes('aria-expanded')).toBe('false')
    }
    await reopened.get('[data-testid="toggle-all-section"]').trigger('click')
    expect(reopened.get('[data-testid="variable-search"]').isVisible()).toBe(true)
    expect(reopened.get('[data-testid="all-variables"] [data-testid="leaf-gain"]').isVisible()).toBe(true)
    expect(server.fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    reopened.unmount()
  })

  it('resizes with keyboard and pointer, keeps search usable and restores local heights', async () => {
    const server = mockPinnedWorkspace(['gain'])
    const props = { deviceConnected: true, latestValues: {} }
    const wrapper = mount(SymbolVariablePanel, { props })
    await flushPromises()
    const handle = wrapper.get('[data-testid="resize-signals-section"]')
    await handle.trigger('keydown', { key: 'ArrowDown' })
    expect(handle.attributes('aria-valuenow')).toBe('200')
    await handle.trigger('pointerdown', { clientY: 100, pointerId: 7, button: 0 })
    window.dispatchEvent(new PointerEvent('pointermove', { clientY: 1000, pointerId: 7 }))
    window.dispatchEvent(new PointerEvent('pointerup', { pointerId: 7 }))
    await nextTick()
    expect(Number(handle.attributes('aria-valuenow'))).toBe(Number(handle.attributes('aria-valuemax')))
    const size = handle.attributes('aria-valuenow')
    await wrapper.get('[data-testid="toggle-signals-section"]').trigger('click')
    expect(wrapper.find('[data-testid="resize-signals-section"]').exists()).toBe(false)
    await wrapper.get('[data-testid="toggle-signals-section"]').trigger('click')
    expect(wrapper.get('[data-testid="resize-signals-section"]').attributes('aria-valuenow')).toBe(size)
    wrapper.unmount()
    const reopened = mount(SymbolVariablePanel, { props })
    await flushPromises()
    expect(reopened.get('[data-testid="resize-signals-section"]').attributes('aria-valuenow')).toBe(size)
    expect(server.fetch.mock.calls.every(([, options]) => !options?.method || options.method === 'GET')).toBe(true)
    reopened.unmount()
  })

  it('combines multi-keyword search with favorites and permits removing a missing favorite', async () => {
    const server = mockPinnedWorkspace(['gain', 'controller.target', 'removed'])
    const wrapper = mount(SymbolVariablePanel, {props: {deviceConnected: true, latestValues: {}}})
    await flushPromises()
    await wrapper.get('[data-testid="variable-favorites"]').setValue(true)
    expect(wrapper.get('[data-testid="missing-pin-removed"] input').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="pin-removed"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="variable-search"]').setValue('controller target')
    await flushPromises()
    expect(wrapper.find('[data-testid="leaf-gain"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="leaf-controller.target"]').exists()).toBe(true)
    expect(server.pins()).toEqual(['gain','controller.target'])
    expect(server.fetch.mock.calls.some(([url]) => url.endsWith('/remove'))).toBe(false)
    wrapper.unmount()
  })

  it('re-resolves favorites when the symbol generation changes without auto-selecting', async () => {
    const server = mockPinnedWorkspace(['gain'])
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    await wrapper.get('[data-testid="variable-favorites"]').setValue(true)
    server.setAvailable([])
    mocks.generation.value = 2
    await flushPromises()
    expect(wrapper.find('[data-testid="missing-pin-gain"]').exists()).toBe(true)
    server.setAvailable(catalogItems.map(item => ({ ...item, address: item.address + 64 })))
    mocks.generation.value = 3
    await flushPromises()
    expect(wrapper.find('[data-testid="missing-pin-gain"]').exists()).toBe(false)
    expect(server.fetch.mock.calls.some(([url]) => url.endsWith('/add'))).toBe(false)
    wrapper.unmount()
  })

  it('shows all multi-keyword matches in the unpinned directory', async () => {
    mockPinnedWorkspace()
    mocks.searchSymbols.mockResolvedValue(catalogItems)
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    await wrapper.get('[data-testid="variable-search"]').setValue('gain, target')
    await flushPromises()
    const list = wrapper.get('[data-testid="all-variables"]')
    expect(list.find('[data-testid="leaf-gain"]').exists()).toBe(true)
    expect(list.find('[data-testid="leaf-controller.target"]').exists()).toBe(true)
    expect(list.find('[data-testid="leaf-controller.enabled"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows newly parsed ordinary roots without changing the active search', async () => {
    const previous = ['gSystemState.ModeSub', 'gSystemState.MotorDriverMode'].map(path => (
      { ...catalogItems[2], path, parent_path: 'gSystemState' }
    ))
    mocks.searchSymbols.mockResolvedValue(previous)
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    await wrapper.get('[data-testid="variable-search"]').setValue('System')
    await flushPromises()
    expect(wrapper.find('[data-testid="branch-System"]').exists()).toBe(false)
    mocks.reparse.mockImplementationOnce(async () => {
      mocks.searchSymbols.mockResolvedValue([
        ...previous, { ...catalogItems[2], path: 'System.WorkMode', parent_path: 'System' },
      ])
      mocks.generation.value++
      return { preserved: [], updated: [], removed: [] }
    })
    await wrapper.get('[data-testid="reparse-symbols"]').trigger('click')
    await flushPromises()
    expect((wrapper.get('[data-testid="variable-search"]').element as HTMLInputElement).value).toBe('System')
    expect(wrapper.get('[data-testid="leaf-System.WorkMode"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="leaf-gSystemState.ModeSub"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('refreshes an automatically replaced symbol generation and stops polling on unmount', async () => {
    vi.useFakeTimers()
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    try {
      await flushPromises()
      mocks.refreshStatus.mockImplementationOnce(async () => { mocks.generation.value = 2 })
      await vi.advanceTimersByTimeAsync(2000)
      await flushPromises()
      expect(mocks.refreshStatus).toHaveBeenCalledOnce()
      expect(mocks.ensureLoaded).toHaveBeenCalledOnce()
      expect(mocks.toastSuccess).toHaveBeenCalledWith('符号已重新加载', 2500)
      expect(wrapper.find('.stale-banner').exists()).toBe(false)
      wrapper.unmount()
      await vi.advanceTimersByTimeAsync(4000)
      expect(mocks.refreshStatus).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('waits for a reload click before applying a changed target layout', async () => {
    vi.useFakeTimers()
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    try {
      await flushPromises()
      mocks.refreshStatus.mockResolvedValue({ file_source_change: { sequence: 1, state: 'awaiting-reload' } })
      await vi.advanceTimersByTimeAsync(2000)
      expect(wrapper.get('[data-testid="reparse-symbols"]').text()).toBe('重新解析')
      expect(wrapper.find('[data-testid="reload-symbols-dialog"]').exists()).toBe(false)
      await vi.advanceTimersByTimeAsync(4000)
      expect(wrapper.find('[data-testid="reload-symbols-dialog"]').exists()).toBe(false)
      expect(wrapper.find('.source-reload-banner').exists()).toBe(true)
      mocks.refreshStatus.mockResolvedValue({ file_source_change: { sequence: 2, state: 'awaiting-reload' } })
      await vi.advanceTimersByTimeAsync(2000)
      expect(wrapper.find('[data-testid="reload-symbols-dialog"]').exists()).toBe(false)
      expect(mocks.reparse).not.toHaveBeenCalled()
      expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).endsWith('/reload-sources'))).toBe(false)
      mocks.refreshStatus.mockImplementationOnce(async () => {
        mocks.generation.value = 2
        return { file_source_change: { sequence: 2, state: 'applied' } }
      })
      await wrapper.get('[data-testid="reparse-symbols"]').trigger('click')
      await flushPromises()
      expect(fetch).toHaveBeenCalledWith('/api/symbols/reload-sources', expect.objectContaining({ method: 'POST' }))
      expect(mocks.toastSuccess).toHaveBeenCalledWith('符号已重新加载', 2500)
      expect(wrapper.get('[data-testid="reparse-symbols"]').text()).not.toContain('重新加载')
    } finally {
      wrapper.unmount()
      mocks.refreshStatus.mockReset()
      vi.useRealTimers()
    }
  })

  it('does not let a timer poll consume the refresh after an explicit reload', async () => {
    vi.useFakeTimers()
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    try {
      await flushPromises()
      mocks.refreshStatus.mockResolvedValue({ file_source_change: { sequence: 1, state: 'awaiting-reload' } })
      await vi.advanceTimersByTimeAsync(2000)
      let finish!: () => void
      vi.mocked(fetch).mockImplementationOnce(() => new Promise(resolve => {
        finish = () => resolve(okJson({ state: 'applied' }))
      }))
      await wrapper.get('.source-reload-banner button').trigger('click')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(2000)
      expect(mocks.refreshStatus).toHaveBeenCalledOnce()
      mocks.refreshStatus.mockImplementationOnce(async () => {
        mocks.generation.value++
        return { file_source_change: { sequence: 2, state: 'applied' } }
      })
      finish()
      await flushPromises()
      expect(mocks.refreshStatus).toHaveBeenCalledTimes(2)
      expect(wrapper.find('.source-reload-banner').exists()).toBe(false)
      expect(mocks.ensureLoaded).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
      mocks.refreshStatus.mockReset()
      vi.useRealTimers()
    }
  })

  it('adds and removes a selected variable through the SuperWatch API', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(okJson({ items: [{ name: 'gain' }] }))
      .mockResolvedValueOnce(okJson({ pins: [], revision: '1', entries: [] }))
      .mockResolvedValueOnce(okJson({ item: { name: 'controller.target' } }))
      .mockResolvedValueOnce(okJson({ item: { name: 'gain', removed: true } }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {}, hiddenChannels: new Set<string>() },
    })
    await flushPromises()

    await wrapper.get('[data-testid="branch-controller"]').trigger('click')
    await wrapper.get('[data-testid="toggle-controller.target"]').setValue(true)
    await flushPromises()
    await wrapper.get('[data-testid="toggle-gain"]').setValue(false)
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledWith('/api/dash/superwatch/add', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ name: 'controller.target' }),
    }))
    expect(fetchMock).toHaveBeenCalledWith('/api/dash/superwatch/remove', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ name: 'gain' }),
    }))
    expect(wrapper.emitted('selection-removed')).toEqual([['gain']])
  })

  it('omits manual add and paste buttons from the search toolbar', async () => {
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    expect(wrapper.find('[data-testid="show-manual-add"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="show-c-layout"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="variable-search"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('opens an unresolved container and applies its pasted C definition', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="container-data_save"]').text()).toContain('待定义')
    await wrapper.get('[data-testid="container-data_save"]').trigger('click')
    expect(wrapper.get('[data-testid="c-layout-variable"]').element).toHaveProperty('value', 'data_save')
    await wrapper.get('[data-testid="c-layout-definition"]').setValue(
      'typedef struct { uint64_t odo; } DATASAVE_TYPEDEF;',
    )
    await wrapper.get('[data-testid="c-layout-pack"]').setValue('4')
    await wrapper.get('[data-testid="apply-c-layout"]').trigger('click')
    await flushPromises()

    expect(mocks.applyCLayout).toHaveBeenCalledWith(
      'data_save',
      'typedef struct { uint64_t odo; } DATASAVE_TYPEDEF;',
      4, undefined,
    )
    expect(mocks.toastSuccess).toHaveBeenCalledWith('已解析 3 个成员')
    expect(wrapper.find('[data-testid="c-layout-modal"]').exists()).toBe(false)
  })

  it('shows an eye only for selected variables and toggles rendering without changing acquisition', async () => {
    const fetchMock = vi.fn().mockResolvedValue(okJson({ items: [{ name: 'gain' }] }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {}, hiddenChannels: new Set<string>() },
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="visibility-controller.target"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="visibility-gain"]').attributes('aria-pressed')).toBe('true')

    await wrapper.get('[data-testid="visibility-gain"]').trigger('click')

    expect(wrapper.emitted('visibility-change')).toEqual([['gain', false]])
    expect(fetchMock.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(0)
  })

  it('shows the hidden state without removing the selected variable', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: {
        deviceConnected: true,
        latestValues: { gain: 1.25 },
        hiddenChannels: new Set(['gain']),
      },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="toggle-gain"]').attributes('checked')).toBeDefined()
    expect(wrapper.get('[data-testid="visibility-gain"]').attributes('aria-pressed')).toBe('false')
    expect(wrapper.get('[data-testid="latest-gain"]').text()).toContain('1.25')
  })

  it('writes a float from the variable row and shows the written value', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: { gain: 1.25 } },
    })
    await flushPromises()
    await wrapper.get('[data-testid="leaf-gain"] button.variable-name').trigger('click')
    await wrapper.get('[data-testid="edit-gain"]').trigger('click')
    await wrapper.get('[data-testid="write-input-gain"]').setValue('1.3')
    await wrapper.get('[data-testid="write-gain"]').trigger('click')
    await flushPromises()

    expect(mocks.writeSymbol).toHaveBeenCalledWith('gain', 1.3, undefined)
    expect(wrapper.get('[data-testid="write-ok-gain"]').text()).toContain('1.3')
  })

  it('writes once from selected or pinned rows and removes the shared selection without unpinning', async () => {
    const server = mockPinnedWorkspace(['gain'])
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: { gain: 1.25 } } })
    await flushPromises()
    await wrapper.get('[data-testid="variable-search"]').setValue('gain')
    await flushPromises()
    await wrapper.get('[data-testid="variable-favorites"]').setValue(true)
    const search = wrapper.get('[data-testid="all-variables"]')
    const selectedName = wrapper.get('button[aria-label="变量操作 gain"]')
    const pinnedName = search.get('[data-testid="leaf-gain"] button.variable-name')
    expect(wrapper.find('.row-actions').exists()).toBe(false)
    await selectedName.trigger('click')
    expect(selectedName.attributes('aria-expanded')).toBe('true')
    await selectedName.trigger('click')
    expect(wrapper.find('.row-actions').exists()).toBe(false)
    expect(mocks.writeSymbol).not.toHaveBeenCalled()
    for (const [name, selector] of [[selectedName, '[data-testid="selected-write-gain"]'], [pinnedName, '[data-testid="edit-gain"]']] as const) {
      await name.trigger('click')
      expect(wrapper.findAll('.row-actions')).toHaveLength(1)
      const open = wrapper.get(selector)
      expect(open.text()).toBe('写入')
      await open.trigger('click')
      expect(wrapper.findAll('[data-testid="write-input-gain"]')).toHaveLength(1)
      const input = wrapper.get('[data-testid="write-input-gain"]')
      await input.setValue('')
      expect(wrapper.get('[data-testid="write-gain"]').attributes('disabled')).toBeDefined()
      await input.setValue('2')
      await wrapper.get('[data-testid="write-gain"]').trigger('click')
      await flushPromises()
      expect(mocks.writeSymbol).toHaveBeenCalledWith('gain', 2, undefined)
    }
    expect(mocks.writeSymbol).toHaveBeenCalledTimes(2)
    await selectedName.trigger('click')
    await wrapper.get('[data-testid="selected-remove-gain"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="selected-remove-gain"]').exists()).toBe(false)
    expect((search.get('[data-testid="toggle-gain"]').element as HTMLInputElement).checked).toBe(false)
    expect(server.pins()).toEqual(['gain'])
    expect(wrapper.emitted('selection-removed')).toEqual([['gain']])
    await pinnedName.trigger('click')
    expect(search.find('[data-testid="remove-gain"]').exists()).toBe(false)
    await search.get('[data-testid="edit-gain"]').trigger('click')
    expect(search.get('[data-testid="write-input-gain"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('preserves selection on a refused removal and allows removing an unresolved symbol by name', async () => {
    const server = mockPinnedWorkspace(['gain'])
    mocks.searchSymbols.mockResolvedValue([])
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    await wrapper.get('button[aria-label="变量操作 gain"]').trigger('click')
    expect(wrapper.get('[data-testid="selected-write-gain"]').attributes('disabled')).toBeDefined()
    server.fetch.mockResolvedValueOnce(okJson({ error: 'busy' }))
    await wrapper.get('[data-testid="selected-remove-gain"]').trigger('click')
    await flushPromises()
    expect(mocks.toastError).toHaveBeenCalledWith('busy')
    expect((wrapper.get('[data-testid="toggle-gain"]').element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.emitted('selection-removed')).toBeUndefined()
    await wrapper.get('[data-testid="selected-remove-gain"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('selection-removed')).toEqual([['gain']])
    wrapper.unmount()
  })

  it('refuses writes while the AXF catalog is stale', async () => {
    mocks.stale.value = true
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: { gain: 1.25 } },
    })
    await flushPromises()
    await wrapper.get('[data-testid="leaf-gain"] button.variable-name').trigger('click')

    expect(wrapper.get('[data-testid="edit-gain"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).not.toContain('AXF 已变化')
  })

  it('shows a write acknowledgement without claiming verification or retrying', async () => {
    mocks.writeSymbol.mockResolvedValueOnce({ path: 'gain', generation: 1, value: 1.3,
      acknowledged: true, verified: false, mode: 'cdc-mux' })
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: { gain: 1.25 } },
    })
    await flushPromises()
    await wrapper.get('[data-testid="leaf-gain"] button.variable-name').trigger('click')
    await wrapper.get('[data-testid="edit-gain"]').trigger('click')
    await wrapper.get('[data-testid="write-input-gain"]').setValue('1.3')
    await wrapper.get('[data-testid="write-gain"]').trigger('click')
    await flushPromises()
    expect(mocks.writeSymbol).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="write-ok-gain"]').text()).toBe('已写入: 1.300000')
    expect(mocks.toastInfo).not.toHaveBeenCalled()
    expect(mocks.toastError).not.toHaveBeenCalled()
  })

  it('expands search matches and restores the previous expansion state when cleared', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    await flushPromises()

    await wrapper.get('[data-testid="variable-search"]').setValue('target')
    await flushPromises()
    expect(wrapper.get('[data-testid="leaf-controller.target"]').exists()).toBe(true)

    await wrapper.get('[data-testid="variable-search"]').setValue('')
    expect(wrapper.find('[data-testid="leaf-controller.target"]').exists()).toBe(false)
  })

  it('shows only selected leaves and their ancestors in selected-only mode', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: { gain: 1.25 } },
    })
    await flushPromises()

    await wrapper.get('[data-testid="selected-only"]').setValue(true)
    expect(wrapper.get('[data-testid="leaf-gain"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="branch-controller"]').exists()).toBe(false)
  })

  it('prunes the saved expansion snapshot when reparse removes branches during search', async () => {
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    await flushPromises()

    await wrapper.get('[data-testid="branch-controller"]').trigger('click')
    await wrapper.get('[data-testid="variable-search"]').setValue('target')
    await flushPromises()
    mocks.items.value = [catalogItems[2]]
    mocks.reparse.mockImplementationOnce(async () => {
      mocks.browseChildren.value = new Map()
      return {
        preserved: ['gain'], updated: [], removed: ['controller.enabled', 'controller.target'],
      }
    })
    await wrapper.get('[data-testid="reparse-symbols"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="variable-search"]').setValue('')
    mocks.items.value = catalogItems
    await nextTick()

    expect(wrapper.get('[data-testid="branch-controller"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="leaf-controller.target"]').exists()).toBe(false)
  })

  it('mounts only the lazy root for an array with thousands of elements', async () => {
    mocks.browseRoots.value = [{
      key: 'values', path: 'values', label: 'values', kind: 'branch',
      type_name: 'float[]', size: 4660 * 4, address: 0x20001000,
      descriptor: null, container: null, child_count: 4660, range_start: null, range_end: null,
    }]
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    await flushPromises()

    expect(wrapper.findAll('.variable-row')).toHaveLength(0)
    expect(wrapper.findAll('.branch-row')).toHaveLength(1)
  })

  it('opens a chosen 256-element range without loading earlier ranges', async () => {
    const valueDescriptor = (index: number) => ({
      ...catalogItems[2],
      path: `values[${index}]`,
      address: 0x20001000 + index * 4,
      type_name: 'uint32_t',
      scalar_kind: 'unsigned',
      parent_path: 'values',
    })
    mocks.browseRoots.value = [{
      key: 'values', path: 'values', label: 'values', kind: 'branch',
      type_name: 'uint32_t[]', size: 1000 * 4, address: 0x20001000,
      descriptor: null, container: null, child_count: 1000, range_start: null, range_end: null,
    }]
    mocks.loadBrowseChildren.mockImplementation(async (node: { key: string }) => {
      const next = new Map(mocks.browseChildren.value)
      if (node.key === 'values') {
        next.set('values', [0, 256, 512, 768].map(start => ({
          key: `values::range:${start}:${Math.min(start + 255, 999)}`,
          path: 'values', label: `[${start}..${Math.min(start + 255, 999)}]`, kind: 'range',
          type_name: 'uint32_t[]', size: 0, address: 0x20001000,
          descriptor: null, container: null,
          child_count: Math.min(256, 1000 - start), range_start: start, range_end: Math.min(start + 255, 999),
        })))
      } else if (node.key === 'values::range:256:511') {
        next.set(node.key, [browseLeaf(valueDescriptor(256)), browseLeaf(valueDescriptor(511))])
      }
      mocks.browseChildren.value = next
    })
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    await flushPromises()

    await wrapper.get('[data-testid="branch-values"]').trigger('click')
    await flushPromises()
    const secondRange = wrapper.findAll('.branch-row').find(row => row.text().includes('[256..511]'))
    expect(secondRange).toBeDefined()
    await secondRange!.trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="leaf-values[256]"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="leaf-values[511]"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="leaf-values[0]"]').exists()).toBe(false)
  })

  it('shows an exact unloaded array path returned by backend search', async () => {
    const descriptor = {
      ...catalogItems[2],
      path: 'values[999]',
      address: 0x20001000 + 999 * 4,
      type_name: 'uint32_t',
      scalar_kind: 'unsigned',
      parent_path: 'values',
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(okJson({ items: [] })))
    mocks.searchSymbols.mockImplementation(async (query: string) => (
      query === 'values[999]' ? [descriptor] : []
    ))
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {} },
    })
    await flushPromises()

    await wrapper.get('[data-testid="variable-search"]').setValue('values[999]')
    await flushPromises()

    expect(wrapper.get('[data-testid="leaf-values[999]"]').exists()).toBe(true)
  })

  it('allows collapsing and reopening an array while searching, then restores browsing state', async () => {
    mocks.searchSymbols.mockResolvedValue([{ ...catalogItems[2], path: 'samples[0]', parent_path: 'samples' }])
    const wrapper = mount(SymbolVariablePanel, { props: { deviceConnected: true, latestValues: {} } })
    await flushPromises()
    await wrapper.get('[data-testid="variable-search"]').setValue('samples')
    await flushPromises()
    const branch = wrapper.get('[data-testid="branch-samples"]')
    expect(branch.attributes('aria-expanded')).toBe('true')
    await branch.trigger('click')
    expect(wrapper.find('[data-testid="leaf-samples[0]"]').exists()).toBe(false)
    expect(branch.attributes('aria-expanded')).toBe('false')
    await branch.trigger('click')
    expect(wrapper.find('[data-testid="leaf-samples[0]"]').exists()).toBe(true)
    await wrapper.get('[data-testid="variable-search"]').setValue('')
    await flushPromises()
    expect(wrapper.find('[data-testid="leaf-controller.target"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it.each([false, true])('configures a bounded array snapshot (search=%s) without changing element selection', async (search) => {
    mocks.browseRoots.value = [{
      key: 'samples', path: 'samples', label: 'samples', kind: 'branch',
      type_name: 'int16_t[]', size: 512 * 2, address: 0x20001000,
      descriptor: null, container: null, child_count: 512, range_start: null, range_end: null,
      array_dimensions: [512], snapshot_eligible: true,
    }]
    const fetchMock = vi.fn().mockResolvedValue(okJson({
      snapshot: { name: 'samples', start_index: 64, count: 32 },
    }))
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(SymbolVariablePanel, {
      props: { deviceConnected: true, latestValues: {}, snapshotPath: null },
    })
    await flushPromises()

    if (search) {
      mocks.searchSymbols.mockResolvedValue([{ ...catalogItems[2], path: 'samples[0]', parent_path: 'samples' }])
      await wrapper.get('[data-testid="variable-search"]').setValue('samples')
      await flushPromises()
    }
    await wrapper.get('[data-testid="snapshot-samples"]').trigger('click')
    expect(wrapper.get('[data-testid="array-snapshot-modal"]').exists()).toBe(true)
    await wrapper.get('[data-testid="array-snapshot-start"]').setValue('64')
    await wrapper.get('[data-testid="array-snapshot-count"]').setValue('32')
    await wrapper.get('[data-testid="array-snapshot-confirm"]').trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/dash/superwatch/array-snapshot/select',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ name: 'samples', start_index: 64, count: 32 }),
      }),
    )
    expect(wrapper.emitted('snapshot-change')).toEqual([['samples']])
    wrapper.unmount()
    vi.unstubAllGlobals()
  })
})
