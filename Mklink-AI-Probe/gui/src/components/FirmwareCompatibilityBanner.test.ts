import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import FirmwareCompatibilityBanner from './FirmwareCompatibilityBanner.vue'
import { setLanguage } from '../composables/useLanguage'

const compatibility = { checked: true, version: 'V4.7.3', warnings: [{
  code: 'firmware_upgrade_required', feature: 'Live writes', feature_zh: '采集中写入',
  required: 'MUX_TARGET=1', message: 'The connected probe does not advertise MUX_TARGET=1.',
}] }

describe('firmware capability guidance', () => {
  it('is absent when capabilities are supported or unknown', () => {
    for (const value of [undefined, { ...compatibility, warnings: [] }]) {
      const wrapper = mount(FirmwareCompatibilityBanner, { props: { compatibility: value } })
      expect(wrapper.find('aside').exists()).toBe(false)
      wrapper.unmount()
    }
  })
  it('lists affected features in both languages without an update action', async () => {
    setLanguage('zh')
    const wrapper = mount(FirmwareCompatibilityBanner, { props: { compatibility } })
    expect(wrapper.text()).toContain('采集中写入')
    expect(wrapper.emitted()).toEqual({})
    expect(wrapper.find('button, a').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('升级')
    setLanguage('en')
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('Live writes')
    expect(wrapper.text()).not.toMatch(/upgrad|updat/i)
    wrapper.unmount()
    setLanguage('zh')
  })
})
