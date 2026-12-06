import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MemoryTab from './MemoryTab.vue'

const api = vi.hoisted(() => ({ readMemory: vi.fn(), writeMemory: vi.fn() }))
const status = ref({ probe_id: 'a', device_generation: 1 })
vi.mock('../../composables/useMklinkApi', () => ({ useMklinkApi: () => ({ deviceStatus: status }) }))
vi.mock('../../composables/useDashboard', () => ({ useDeviceApi: () => api }))
vi.mock('../../composables/useToast', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn() }) }))
vi.mock('../../composables/useDashboardSetup', () => ({ useDashboardSetup: () => ({ connecting: false, quickConnect: vi.fn() }) }))

function response(address: string, size: number, data_hex = '00010203') {
  return { address: '0x' + Number(address).toString(16), size, data_hex }
}
beforeEach(() => {
  vi.resetAllMocks()
  status.value = { probe_id: 'a', device_generation: 1 }
  api.readMemory.mockImplementation(async (address: string, size: number) => response(address, size))
})
describe('Memory addresses', () => {
  it('preserves an unaligned write address through automatic and manual read-back', async () => {
    api.readMemory.mockResolvedValue(response('0x20001000', 64))
    api.writeMemory.mockResolvedValue({})
    const wrapper = mount(MemoryTab, { props: { deviceConnected: true } })
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    const inputs = wrapper.findAll('.mem-write input')
    expect(inputs[0].element.value).toBe('0x20001000')
    await inputs[0].setValue('0x20001001')
    await inputs[1].setValue('A1B2C3')
    await wrapper.get('.mem-write button').trigger('click')
    await flushPromises()
    expect(inputs[0].element.value).toBe('0x20001001')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    await inputs[1].setValue('010203')
    await wrapper.get('.mem-write button').trigger('click')
    await flushPromises()
    expect(api.writeMemory.mock.calls).toEqual([
      ['0x20001001', 'A1B2C3'], ['0x20001001', '010203'],
    ])
    wrapper.unmount()
  })

  it('switches snapshots and independent write drafts without device I/O, and reuses equivalent addresses', async () => {
    const w = mount(MemoryTab, { props: { deviceConnected: true } })
    const read = async (addr: string, count: number) => {
      await w.get('form .addr-input').setValue(addr)
      await w.get('.size-input').setValue(count)
      await w.get('form').trigger('submit')
      await flushPromises()
    }
    await read('0x1000', 8)
    await w.get('.mem-write input').setValue('0x1001')
    await w.findAll('.mem-write input')[1].setValue('ee')
    await w.get('.add-address').trigger('click')
    expect(w.get<HTMLInputElement>('form .addr-input').element.value).toBe('')
    expect(w.find('.mem-write').exists()).toBe(false)
    await read('0x2000', 16)
    expect(w.get<HTMLInputElement>('.mem-write input').element.value).toBe('0x2000')
    expect(w.findAll<HTMLInputElement>('.mem-write input')[1].element.value).toBe('')
    await w.get('.address-chip button').trigger('click')
    expect(w.get<HTMLInputElement>('.size-input').element.value).toBe('8')
    expect(w.get('.hex-addr').text()).toBe('00001000')
    expect(w.get<HTMLInputElement>('.mem-write input').element.value).toBe('0x1001')
    expect(w.findAll<HTMLInputElement>('.mem-write input')[1].element.value).toBe('ee')
    expect(api.readMemory).toHaveBeenCalledTimes(2)
    expect(api.writeMemory).not.toHaveBeenCalled()
    await read('4096', 32)
    expect(w.findAll('.address-chip')).toHaveLength(2)
    await w.get('.address-chip .remove-address').trigger('click')
    expect(w.get('.hex-addr').text()).toBe('00002000')
    await w.get('.remove-address').trigger('click')
    expect(w.find('.mem-result').exists()).toBe(false)
    expect(api.readMemory).toHaveBeenCalledTimes(3)
    w.unmount()
  })

  it('keeps late reads and write read-backs on their originating address', async () => {
    const w = mount(MemoryTab, { props: { deviceConnected: true } })
    await w.get('form').trigger('submit')
    await flushPromises()
    let finishRead!: (value: ReturnType<typeof response>) => void
    api.readMemory.mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve }))
    await w.get('form .addr-input').setValue('0x3000')
    await w.get('form').trigger('submit')
    await w.get('.address-chip button').trigger('click')
    finishRead(response('0x3000', 64, 'ef'))
    await flushPromises()
    expect(w.get('.hex-addr').text()).toBe('20000000')
    let finishWrite!: () => void
    api.writeMemory.mockImplementationOnce(() => new Promise<void>(resolve => { finishWrite = resolve }))
    await w.findAll('.mem-write input')[1].setValue('bb')
    await w.get('.mem-write button').trigger('click')
    await w.findAll('.address-chip')[1].get('button').trigger('click')
    finishWrite()
    await flushPromises()
    expect(api.readMemory).toHaveBeenLastCalledWith('0x20000000', 64)
    expect(w.get('.hex-byte').text()).toBe('EF')
    w.unmount()
  })

  it('keeps good snapshots after a failed read and discards data and pending writes across devices', async () => {
    const w = mount(MemoryTab, { props: { deviceConnected: true } })
    await w.get('form').trigger('submit')
    await flushPromises()
    api.readMemory.mockRejectedValueOnce(new Error('busy'))
    await w.get('form .addr-input').setValue('0xdead')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(w.findAll('.address-chip')).toHaveLength(1)
    await w.get('.address-chip button').trigger('click')
    let finishWrite!: () => void
    api.writeMemory.mockImplementationOnce(() => new Promise<void>(resolve => { finishWrite = resolve }))
    await w.findAll('.mem-write input')[1].setValue('bb')
    await w.get('.mem-write button').trigger('click')
    status.value = { probe_id: 'b', device_generation: 1 }
    finishWrite()
    await flushPromises()
    expect(w.find('.address-chip').exists()).toBe(false)
    expect(w.find('.mem-write').exists()).toBe(false)
    expect(api.readMemory).toHaveBeenCalledTimes(2)
    let finishRead!: (value: ReturnType<typeof response>) => void
    api.readMemory.mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve }))
    await w.get('form').trigger('submit')
    await w.setProps({ deviceConnected: false })
    await w.setProps({ deviceConnected: true })
    finishRead(response('0x20000000', 64))
    await flushPromises()
    expect(w.find('.address-chip').exists()).toBe(false)
    w.unmount()
  })
})
