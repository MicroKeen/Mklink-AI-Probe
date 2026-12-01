import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DesktopCloseDialog from './DesktopCloseDialog.vue'

const bridge = vi.hoisted(() => ({ invoke: vi.fn(), listen: vi.fn() }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: bridge.invoke }))
vi.mock('@tauri-apps/api/event', () => ({ listen: bridge.listen }))
let requestClose: () => Promise<void>
beforeEach(() => {
  const saved = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value),
  })
  bridge.invoke.mockReset().mockResolvedValue(false)
  bridge.listen.mockReset().mockImplementation(async (_name, callback) => {
    requestClose = callback
    return vi.fn()
  })
})

describe('desktop close preference', () => {
  for (const action of ['hide', 'exit'] as const) {
    it(`remembers ${action} when checked across a new window`, async () => {
      const wrapper = mount(DesktopCloseDialog, { attachTo: document.body })
      await flushPromises()
      await requestClose()
      expect(wrapper.get('dialog').element.open).toBe(true)
      expect(wrapper.get('input').element.checked).toBe(false)
      await wrapper.get('input').setValue(true)
      await wrapper.get(`[data-testid="close-${action}"]`).trigger('click')
      expect(bridge.invoke).toHaveBeenCalledWith('resolve_desktop_close', { action })
      wrapper.unmount()
      const reopened = mount(DesktopCloseDialog, { attachTo: document.body })
      await flushPromises()
      bridge.invoke.mockClear()
      await requestClose()
      expect(reopened.get('dialog').element.open).toBe(false)
      expect(bridge.invoke).toHaveBeenCalledWith('resolve_desktop_close', { action })
      reopened.unmount()
    })
  }
  it('honors an early close and prompts again after a one-time choice or Escape', async () => {
    bridge.invoke.mockResolvedValueOnce(true)
    const wrapper = mount(DesktopCloseDialog, { attachTo: document.body })
    await flushPromises()
    expect(wrapper.get('dialog').element.open).toBe(true)
    await requestClose()
    await wrapper.get('[data-testid="close-hide"]').trigger('click')
    await flushPromises()
    await requestClose()
    expect(wrapper.get('dialog').element.open).toBe(true)
    await wrapper.get('input').setValue(true)
    await wrapper.get('dialog').trigger('cancel')
    expect(bridge.invoke).toHaveBeenCalledWith('resolve_desktop_close', { action: 'cancel' })
    await flushPromises()
    await requestClose()
    expect(wrapper.get('dialog').element.open).toBe(true)
    expect(wrapper.get('input').element.checked).toBe(false)
    wrapper.unmount()
  })
})
