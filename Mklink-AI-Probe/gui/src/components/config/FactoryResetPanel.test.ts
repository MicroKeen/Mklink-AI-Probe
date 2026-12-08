import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import FactoryResetPanel from './FactoryResetPanel.vue'
import { setLanguage } from '../../composables/useLanguage'

const uid = '0123456789ABCDEF'
const props = { probeId: 'usb-test', generation: 2, present: true, busy: false }
beforeEach(() => {
  const values = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    get length() { return values.size },
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  })
  setLanguage('zh')
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

function fixture(model = 'V4', supported = true) {
  const status = { probe_id: props.probeId, model, supported, uid, generation: 2, phase: 0, last_request_id: '0'.repeat(32) }
  const calls: { action: string; body: Record<string, any> }[] = []
  let lose = false
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    const action = url.split('/').pop()!
    const body = JSON.parse(options.body as string)
    calls.push({ action, body })
    if (action === 'submit') {
      if (lose) throw new Error('ack lost')
      return { ok: true, json: async () => ({ ...status, generation: 3, phase: 1, last_request_id: body.request_id }) }
    }
    return { ok: true, json: async () => ({ ...status }) }
  }))
  const wrapper = mount(FactoryResetPanel, { props, global: { stubs: { teleport: true } } })
  async function review() { await wrapper.get('[data-testid=factory-review]').trigger('click'); await flushPromises() }
  return { wrapper, calls, status, review, loseAck: () => { lose = true } }
}
it.each(['V3', 'V4'])('identifies %s and cancels before any write', async model => {
  const { wrapper, review, calls } = fixture(model)
  await review()
  expect(wrapper.get('[role=alertdialog]').text()).toContain(model + ' · ' + uid)
  expect(wrapper.get('[role=alertdialog]').text()).toContain('累计烧录次数')
  await wrapper.get('[data-testid=confirmation-cancel]').trigger('click')
  expect(wrapper.find('[role=alertdialog]').exists()).toBe(false)
  expect(calls.map(c => c.action)).toEqual(['status'])
  expect(localStorage.getItem('mklink.factory-reset.usb-test')).toBeNull()
  wrapper.unmount()
})
it('rejects old firmware and closes stale confirmations on probe changes', async () => {
  const old = fixture('V4', false)
  await old.review()
  expect(old.wrapper.text()).toContain('当前固件不支持')
  expect(old.wrapper.find('[role=alertdialog]').exists()).toBe(false)
  old.wrapper.unmount()
  const current = fixture()
  await current.review()
  await current.wrapper.setProps({ generation: 3 })
  expect(current.wrapper.find('[role=alertdialog]').exists()).toBe(false)
  expect(current.calls.map(c => c.action)).toEqual(['status'])
  current.wrapper.unmount()
})
it.each([true, false])('verifies only a matching completed readback, lost ack %s', async lost => {
  vi.useFakeTimers()
  const { wrapper, review, calls, status, loseAck } = fixture()
  if (lost) loseAck()
  await review()
  await wrapper.get('[data-testid=confirmation-accept]').trigger('click')
  await flushPromises()
  expect(calls.map(c => c.action)).toEqual(['status', 'submit'])
  const request = calls[1]!.body
  expect(request.request_id).toMatch(/^[0-9a-f]{32}$/)
  expect(request).toMatchObject({ confirm: true, uid, generation: 2 })
  expect(wrapper.text()).not.toContain('已核实下载器恢复出厂完成')
  status.generation = 3
  status.last_request_id = 'f'.repeat(32)
  await vi.advanceTimersByTimeAsync(1600)
  expect(wrapper.text()).not.toContain('已核实下载器恢复出厂完成')
  status.last_request_id = request.request_id
  await vi.advanceTimersByTimeAsync(1600)
  expect(wrapper.text()).toContain('已核实下载器恢复出厂完成')
  expect(calls.filter(c => c.action === 'submit')).toHaveLength(1)
  expect(localStorage.getItem('mklink.factory-reset.usb-test')).toBeNull()
  wrapper.unmount()
})
