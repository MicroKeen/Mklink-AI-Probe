import { flushPromises, shallowMount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import App from '../App.vue'
import { setLanguage } from '../composables/useLanguage'

const endpoint = '/_runtime/remote-windows/fixture'
const online = { connected: true, endpoint: '', peer: 'fixture@example.org', identity: { probe_id: 'fixture' } }
const finished = { connected: false, ended: true, endpoint: '', identity: online.identity }
const backendState = ref('alive')
const fetch = vi.fn()
const stopHealthPolling = vi.fn()
const stopStatusPolling = vi.fn()
const stopLease = vi.fn()
let wrapper: VueWrapper

vi.mock('../lib/runtimeEndpoint', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/runtimeEndpoint')>(),
  IS_REMOTE: true, get API_BASE() { return endpoint },
}))
vi.mock('vue-router', () => ({ useRouter: () => ({}), useRoute: () => ({ name: 'dashboard' }) }))
vi.mock('../lib/sharedRuntimeView', () => ({ startSharedRuntimeView: () => stopLease }))
vi.mock('../composables/useBackendHealth', () => ({
  useBackendHealth: () => ({
    backendState, authenticationRequired: ref(false), sharedRuntime: ref(true),
    startHealthPolling: vi.fn(), stopHealthPolling, isTauri: false,
  }),
}))
vi.mock('../composables/useMklinkApi', () => ({
  useMklinkApi: () => ({
    deviceStatus: ref({ connected: true }), startStatusPolling: vi.fn(), stopStatusPolling,
    restoreSymbolTracking: vi.fn(),
  }),
}))
vi.mock('../composables/useAppUpdater', () => ({
  useAppUpdater: () => ({ state: ref('idle'), checkForUpdates: vi.fn(), cancelQueuedInstall: vi.fn() }),
}))

beforeEach(() => {
  setLanguage('zh')
  backendState.value = 'alive'
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.stubGlobal('fetch', fetch)
})
afterEach(() => {
  wrapper?.unmount()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  setLanguage('zh')
})
function open() {
  wrapper = shallowMount(App, {
    global: { stubs: { RemoteSessionBar: false, RelayHealthPanel: false, DashboardView: true, RouterView: true } },
  })
}
const response = (value: unknown) => ({ ok: true, json: async () => value })
const bar = () => wrapper.get('[data-testid="remote-session-bar"]')

it('pauses during recovery and reconciles a previous job once per new channel', async () => {
  const health = { recovering: true, remaining_s: 18, generation: 0, events: [] }
  const restored = { ...health, recovering: false, generation: 1, jobs: [{ action: 'flash', state: 'unknown' }] }
  fetch.mockResolvedValueOnce(response({ ...online, connected: false, health }))
    .mockResolvedValue(response({ ...online, health: restored }))
  const notify = vi.fn()
  window.addEventListener('mklink:relay-restored', notify)
  try {
    open()
    await flushPromises()
    expect(bar().text()).toContain('操作已暂停')
    expect(bar().find('[role="alert"]').exists()).toBe(false)
    await vi.advanceTimersByTimeAsync(7000)
    expect(bar().text()).toContain('结果待确认，请勿重复提交')
    expect(notify).toHaveBeenCalledTimes(1)
  } finally {
    window.removeEventListener('mklink:relay-restored', notify)
  }
})

it.each([['lan', '局域网直连'], ['relay', '云端中继']])('finishes an approved %s window without reporting a lost connection', async (transport, label) => {
  fetch.mockResolvedValueOnce(response({ ...online, transport })).mockResolvedValue(response(finished))
  open()
  expect(bar().text()).not.toContain('已断开')
  await flushPromises()
  expect(bar().text()).toContain('fixture@example.org')
  expect(bar().text()).toContain(label)
  expect(bar().text()).toContain('已连接')
  if (transport === 'relay') await vi.advanceTimersByTimeAsync(3000)
  // On LAN the health request fails before the next session-status poll.
  backendState.value = 'dead'
  await wrapper.vm.$nextTick()
  expect(wrapper.find('[data-testid="backend-interrupted"]').exists()).toBe(false)
  await flushPromises()
  expect(bar().get('[role="status"]').text()).toBe('协助已结束。')
  expect(bar().text()).not.toContain('fixture@example.org')
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  expect(wrapper.find('.app-main').attributes()).toHaveProperty('inert')
  expect(stopStatusPolling).toHaveBeenCalledOnce()
  expect(stopHealthPolling).toHaveBeenCalledOnce()
  expect(stopLease).toHaveBeenCalledOnce()
  await vi.advanceTimersByTimeAsync(9000)
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch.mock.calls.every(([url]) => url === endpoint)).toBe(true)
  setLanguage('en')
  await flushPromises()
  expect(bar().text()).toContain('Session ended.')
})

it.each(['disconnected', 'unreachable'])('still warns when the window is %s', async cause => {
  if (cause === 'unreachable') fetch.mockRejectedValueOnce(new Error('unavailable'))
  else fetch.mockResolvedValueOnce(response({ ...online, connected: false }))
  fetch.mockResolvedValue(response({}))
  open()
  await flushPromises()
  expect(bar().get('[role="alert"]').text()).toContain('连接已断开')
  expect(stopLease).not.toHaveBeenCalled()
  expect(stopStatusPolling).not.toHaveBeenCalled()
})

it('can receive a normal end before the first health check finishes', async () => {
  backendState.value = 'starting'
  fetch.mockResolvedValue(response(finished))
  open()
  await flushPromises()
  expect(bar().text()).toContain('协助已结束')
  expect(wrapper.find('[data-testid="backend-starting"]').exists()).toBe(false)
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
})
