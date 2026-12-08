import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, it, expect, vi } from 'vitest'
import WorkVolumePanel from './WorkVolumePanel.vue'
import { setLanguage } from '../composables/useLanguage'

vi.mock('../lib/downloadProbe', () => ({ selectDownloadProbe: async (id: string) => ({ 'X-MKLink-Probe': id, 'X-MKLink-Device-Generation': '8' }) }))
const uid = '1122334455667788'
beforeEach(() => {
  const storage = new Map<string,string>()
  vi.stubGlobal('localStorage', { getItem: (k: string) => storage.get(k) ?? null,
    setItem: (k: string, v: string) => storage.set(k, v), removeItem: (k: string) => storage.delete(k) })
  setLanguage('zh')
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })
function fixture(media = 2, supported = true) {
  const state = { probe_id: 'probe', uid, generation: 3, last_request_id: '0'.repeat(32), phase: 0, supported, media_state: media, volume: 'G:' }
  const writes: { request_id: string; uid: string; confirm: boolean }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/submit')) {
      writes.push(JSON.parse(String(init.body)))
      throw new Error('USB disconnected before acknowledgement')
    }
    return { ok: true, json: async () => ({ ...state }) }
  }))
  const view = mount(WorkVolumePanel, { props: { model: 'V3', probeId: 'probe', busy: false }, global: { stubs: { teleport: true } } })
  return { state, writes, view }
}
it('reviews the selected volume and cancels without submitting', async () => {
  const { writes, view } = fixture()
  await flushPromises()
  await view.get('button').trigger('click')
  await flushPromises()
  expect(view.get('[role=alertdialog]').text()).toContain('V3 · ' + uid + ' · G:')
  expect(view.get('[role=alertdialog]').text()).toContain('配对凭据')
  await view.get('[data-testid=confirmation-cancel]').trigger('click')
  expect(writes).toHaveLength(0)
  expect(view.find('[role=alertdialog]').exists()).toBe(false)
  view.unmount()
})
it.each([0, 1, 3])('never offers formatting for media state %s', async state => {
  const { view } = fixture(state)
  await flushPromises()
  expect(view.text()).not.toContain('准备加密作业盘…')
  view.unmount()
})
it('directs older firmware to update before formatting', async () => {
  const { view } = fixture(2, false)
  await flushPromises()
  expect(view.text()).toContain('升级下载器固件')
  expect(view.find('button').exists()).toBe(false)
  view.unmount()
})
it('sends once and waits for the same request and the mounted volume after a lost receipt', async () => {
  vi.useFakeTimers()
  const { view, writes, state } = fixture()
  await flushPromises()
  await view.get('button').trigger('click')
  await flushPromises()
  await view.get('[data-testid=confirmation-accept]').trigger('click')
  await flushPromises()
  expect(writes[0]).toMatchObject({ uid, confirm: true, generation: 3 })
  Object.assign(state, { phase: 2, media_state: 1 })
  await vi.advanceTimersByTimeAsync(1600)
  expect(view.emitted('ready')).toBeUndefined()
  state.last_request_id = writes[0]!.request_id
  state.volume = ''
  await vi.advanceTimersByTimeAsync(1600)
  expect(view.emitted('ready')).toBeUndefined()
  state.volume = 'J:'
  await vi.advanceTimersByTimeAsync(1600)
  expect(view.emitted('ready')).toHaveLength(1)
  expect(writes).toHaveLength(1)
  expect(localStorage.getItem('mklink.work-volume.probe')).toBeNull()
  view.unmount()
})
