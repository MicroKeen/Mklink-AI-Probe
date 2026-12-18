import { mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import WorkbenchMore from './WorkbenchMore.vue'

it('keeps actions mounted and reachable across focus changes and resize', async () => {
  const wrapper = mount(WorkbenchMore, {
    props:{compact:true, editing:true}, attachTo:document.body,
    slots:{default:'<select><option>Waveform</option></select><button>Load</button>'},
  })
  const trigger = wrapper.get('[data-testid=workbench-more]')
  vi.spyOn(trigger.element, 'getBoundingClientRect').mockReturnValue(new DOMRect(100, 60, 80, 32))
  const selector = wrapper.get('select')
  const action = wrapper.get('.extra-actions button')
  const other = document.body.appendChild(document.createElement('button'))
  try {
    await trigger.trigger('click')
    await nextTick()
    expect(document.activeElement).toBe(selector.element)
    await wrapper.setProps({compact:false})
    await selector.trigger('focusout', { relatedTarget:action.element })
    expect(trigger.attributes('aria-expanded')).toBe('true')
    action.element.focus()
    await action.trigger('keydown',{key:'Escape'})
    expect(document.activeElement).toBe(trigger.element)
    other.focus()
    await nextTick()
    await nextTick()
    expect(trigger.isVisible()).toBe(false)
    expect(wrapper.get('select').element).toBe(selector.element)
    expect(action.isVisible()).toBe(true)
  } finally { wrapper.unmount(); other.remove() }
})
