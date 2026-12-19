import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { display, resetDisplay } from '../composables/useDisplayLayout'
import DisplayMenu from './DisplayMenu.vue'

it('resets only the visible regions independently of scale, density and live zoom', async () => {
  Object.assign(display, { navigation:'closed', dashboard:'open', signals:'closed', scale:125, density:'compact', linkTime:true })
  const wrapper = mount(DisplayMenu, { props:{dashboard:true, tab:'workbench'} })
  try {
    await wrapper.get('[data-testid=reset-regions]').trigger('click')
    expect(display).toMatchObject({navigation:'auto', dashboard:'auto', signals:'closed', scale:125, density:'compact', linkTime:true})
    await wrapper.setProps({tab:'superwatch'})
    await wrapper.get('[data-testid=reset-regions]').trigger('click')
    expect(display.signals).toBe('auto')
    await wrapper.get('[data-testid=reset-display]').trigger('click')
    expect(display).toMatchObject({scale:100, density:'normal', linkTime:false})
  } finally { wrapper.unmount(); resetDisplay() }
})
