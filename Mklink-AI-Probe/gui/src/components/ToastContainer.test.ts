import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import ToastContainer from './ToastContainer.vue'
import { useToast } from '../composables/useToast'
import { writeClipboard } from '../lib/writeClipboard'

vi.mock('../lib/writeClipboard', () => ({ writeClipboard: vi.fn() }))

it('copies the full guidance and fault code without dismissing the notification', async () => {
  const toast = useToast()
  const wrapper = mount(ToastContainer)
  try {
    toast.error('Runtime HTTP 500: {"detail":"Multiplex target status 5; target access failed. (opcode 0x13)"}', 0)
    await flushPromises()
    const message = wrapper.get('[role=alert]').text()
    expect(message).toContain('SWDIO')
    expect(message).toContain('0x13 · HTTP 500')
    expect(wrapper.get('button').text()).toBe('复制')
    expect(writeClipboard).not.toHaveBeenCalled()
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(writeClipboard).toHaveBeenCalledWith(message)
    expect(wrapper.get('button').text()).toBe('已复制')
    expect(wrapper.get('[role=alert]').text()).toBe(message)
  } finally {
    toast.toasts.value.length = 0
    wrapper.unmount()
  }
})
