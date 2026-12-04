import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import SelectedSignals from './SelectedSignals.vue'
import { useWatchWorkspace } from '../../composables/useWatchWorkspace'

afterEach(() => vi.unstubAllGlobals())
it('hides the selected row in a standalone variable view while keeping controlled waveform catalogs readable', async () => {
  const workspace = { version: 2, groups: [{ id: 'main', name: 'Main', collapsed: false, height: 200 }], panes: [{ id: 'main' }], signals: {} }
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ workspace, revision: '1' }) })))
  const wrapper = mount(SelectedSignals, { props: { paths: ['rpm'], values: {}, hidden: new Set(['rpm']), hideRows: true } })
  await flushPromises()
  expect((wrapper.get('.selected-signal').element as HTMLElement).style.display).toBe('none')
  await wrapper.setProps({ hideRows: false })
  expect((wrapper.get('.selected-signal').element as HTMLElement).style.display).not.toBe('none')
  wrapper.unmount()
})
it('publishes shared group updates to every SuperWatch instance without affecting RTT viewers', async () => {
  const left = { mode: 'SuperWatch', setWorkspace: vi.fn() }, right = { mode: 'SuperWatch', setWorkspace: vi.fn() }, rtt = { mode: 'RTT', setWorkspace: vi.fn() }
  ;(window as any).__waveformViewers = { left, right, rtt }
  const workspace = { version: 2, groups: [{ id: 'main', name: 'Main', collapsed: false, height: 200 }], panes: [{ id: 'main' }], signals: {} }
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ workspace, revision: 'shared' }) })))
  await useWatchWorkspace().load()
  expect(left.setWorkspace).toHaveBeenCalledWith(workspace)
  expect(right.setWorkspace).toHaveBeenCalledWith(workspace)
  expect(rtt.setWorkspace).not.toHaveBeenCalled()
  delete (window as any).__waveformViewers
})
it('routes semantic styles through shared persistence, rejects invalid formulas and reports conflicts', async () => {
  let fail = false
  let workspace: any = { version: 2, defaultGroup: 'main', groups: [{ id: 'main', name: 'Main', collapsed: false, height: 200 }], panes: [{ id: 'main' }], signals: {} }
  const request = vi.fn(async (_url: any, init?: RequestInit) => {
    if (fail && init) return { ok: false, json: async () => ({ detail: 'revision conflict' }) }
    if (init) workspace = JSON.parse(String(init.body)).workspace
    return { ok: true, json: async () => ({ workspace: structuredClone(workspace), revision: 'r' }) }
  })
  vi.stubGlobal('fetch', request)
  const first = mount(SelectedSignals, { props: { paths: ['rpm'], values: {} } })
  const second = mount(SelectedSignals, { props: { paths: ['rpm'], values: {} } })
  await flushPromises()
  await first.vm.execute('signals.style.set', { paths: ['rpm'], formula: 'x * 2', alias: 'Speed' })
  expect(second.vm.read().styles.rpm).toMatchObject({ formula: 'x * 2', alias: 'Speed' })
  await expect(first.vm.execute('signals.style.set', { paths: ['rpm'], formula: 'window.alert(x)' })).rejects.toThrow()
  await expect(first.vm.execute('signals.group.remove', { id: 'main' })).rejects.toThrow('final group')
  fail = true
  await expect(first.vm.execute('signals.style.set', { paths: ['rpm'], alias: 'Lost' })).rejects.toThrow('revision conflict')
  expect(second.vm.read().styles.rpm.alias).toBe('Speed')
  expect(request.mock.calls.every(([url]) => String(url).endsWith('/workspace'))).toBe(true)
  first.unmount(); second.unmount()
})
it('configures a formula and individual color and merges a separated group without changing samples', async () => {
  let workspace:any={version:2,defaultGroup:'main',groups:[{id:'main',name:'波形',height:240},{id:'adc',name:'分离',height:200}],panes:[{id:'main'},{id:'adc'}],signals:{adc:{group:'adc',pane:'adc'}}}
  const request=vi.fn(async (_url:any,init?:RequestInit) => {
    if(init) workspace=JSON.parse(String(init.body)).workspace
    return {ok:true,json:async()=>({workspace:structuredClone(workspace),revision:'revision'})}
  })
  vi.stubGlobal('fetch', request)
  const values={adc:4095}
  const wrapper=mount(SelectedSignals,{props:{paths:['adc'],values}})
  await flushPromises()
  await wrapper.get('[aria-label="曲线设置 adc"]').trigger('click')
  await wrapper.get('[aria-label="计算公式"]').setValue('x * 3.3 / 4095')
  await wrapper.get('[aria-label="曲线颜色"]').setValue('#00aaff')
  await wrapper.get('.curve-settings button').trigger('click'); await flushPromises()
  expect(workspace.signals.adc).toMatchObject({formula:'x * 3.3 / 4095',color:'#00aaff'})
  expect(wrapper.find('.converted-value').text()).toContain('3.300000')
  expect(wrapper.find('.converted-value').text()).toContain('4095')
  await wrapper.get('[aria-label="合并 分离"]').trigger('click'); await flushPromises()
  expect(workspace.groups).toHaveLength(1)
  expect(workspace.signals.adc).toMatchObject({group:'main',pane:'main',formula:'x * 3.3 / 4095',color:'#00aaff'})
  await wrapper.get('[aria-label="曲线设置 adc"]').trigger('click')
  await wrapper.get('[aria-label="计算公式"]').setValue('window.alert(x)')
  expect(wrapper.get<HTMLInputElement>('[aria-label="曲线颜色"]').element.value).toBe('#00aaff')
  await wrapper.get('.curve-settings button').trigger('click'); await flushPromises()
  expect(wrapper.find('[role=alert]').exists()).toBe(true)
  expect(workspace.signals.adc.formula).toBe('x * 3.3 / 4095')
  expect(values).toEqual({adc:4095})
  expect(request.mock.calls.every(([url])=>String(url).endsWith('/workspace'))).toBe(true)
  wrapper.unmount()
})
it('reads the associated plot color and only saves fields edited in the dialog', async () => {
  const prefs = useWatchWorkspace()
  const main = { mode: 'SuperWatch', getChannelColor: () => '#111111' }
  const motor = { mode: 'SuperWatch', getChannelColor: () => '#3898EC' }
  vi.stubGlobal('__waveformViewers', { SuperWatch: main, motor, vofa: { mode: 'VOFA', getChannelColor: () => '#abcdef' } })
  let workspace = { version: 2, groups: [{ id: 'main' }], panes: [{ id: 'main' }], signals: {} }
  vi.stubGlobal('fetch', vi.fn(async (_url, init?: RequestInit) => {
    if (init) workspace = JSON.parse(String(init.body)).workspace
    return { ok: true, json: async () => ({ workspace: structuredClone(workspace), revision: '1' }) }
  }))
  const wrapper = mount(SelectedSignals, { props: { paths: ['rpm'], values: {}, viewerId: 'motor' } })
  await flushPromises()
  const open = () => wrapper.get('[aria-label="曲线设置 rpm"]').trigger('click')
  const picker = () => wrapper.get<HTMLInputElement>('[aria-label="曲线颜色"]')
  const apply = async () => { await wrapper.get('.curve-settings button').trigger('click'); await flushPromises() }
  await open()
  expect(picker().element.value).toBe('#3898ec')
  await wrapper.get('[aria-label="计算公式"]').setValue('x * 2')
  await apply()
  expect(prefs.style('rpm').formula).toBe('x * 2')
  expect(prefs.style('rpm')).not.toHaveProperty('color')
  // A style edit from another control while the dialog is open must survive Apply.
  await open()
  await prefs.setStyle(['rpm'], { color: '#008800' })
  await wrapper.get('[aria-label="计算公式"]').setValue('')
  await apply()
  expect(prefs.style('rpm')).toMatchObject({ formula: '', color: '#008800' })
  await open()
  await prefs.setStyle(['rpm'], { formula: 'x / 2' })
  await picker().setValue('#ccbb00')
  await apply()
  expect(prefs.style('rpm')).toMatchObject({ formula: 'x / 2', color: '#ccbb00' })
  wrapper.unmount()
})
it('resolves a standalone color only from agreeing SuperWatch plots or shared settings', () => {
  const prefs = useWatchWorkspace()
  const left = { mode: 'SuperWatch', getChannelColor: () => '#aabbcc' }
  const right = { mode: 'SuperWatch', getChannelColor: () => '#AABBCC' }
  vi.stubGlobal('__waveformViewers', { left, right, vofa: { mode: 'VOFA', getChannelColor: () => '#aaaaaa' } })
  expect(prefs.curveColor('standalone-signal', null)).toBe('#aabbcc')
  right.getChannelColor = () => '#bbccdd'
  expect(prefs.curveColor('standalone-signal', null)).toBeUndefined()
})
it('persists Chinese aliases and folding/assignments without acquisition calls', async () => {
  let revision=0
  let workspace:any={version:2,groups:[{id:'motor',name:'电机',collapsed:false,height:200},{id:'c',name:'电压',collapsed:false,height:200}],panes:[{id:'a',name:'速度',height:200},{id:'b',name:'电流',height:200},{id:'c',name:'电压',height:200}],signals:{rpm:{alias:'目标转速',group:'motor',pane:'a',emphasis:false}}}
  const fetch=vi.fn(async (_url:any,init?:RequestInit)=> {
    if(init) {workspace=JSON.parse(String(init.body)).workspace;revision++}
    return {ok:true,json:async()=>({workspace:structuredClone(workspace),revision:String(revision)})}
  })
  vi.stubGlobal('fetch',fetch)
  const wrapper=mount(SelectedSignals,{props:{paths:['rpm','amps'],values:{rpm:800,amps:3}}})
  await flushPromises()
  expect(wrapper.text()).toContain('目标转速')
  const fold=wrapper.findAll('.group-heading button')[0]
  await fold.trigger('click');await flushPromises()
  expect((wrapper.find('.selected-signal').element as HTMLElement).style.display).toBe('none')
  expect(workspace.groups[0].collapsed).toBe(true)
  await fold.trigger('click');await flushPromises()
  await wrapper.get('[aria-label="强调 rpm"]').trigger('click');await flushPromises()
  expect(workspace.signals.rpm.emphasis).toBe(true)
  expect(wrapper.findAll('header button').map(b => b.text())).not.toContain('整理')
  await wrapper.get('button[aria-label="重命名变量 rpm"]').trigger('click')
  const aliasInput=wrapper.get<HTMLInputElement>('input[aria-label="重命名变量 rpm"]')
  aliasInput.element.value='主轴转速'
  await aliasInput.trigger('input')
  await wrapper.setProps({values:{rpm:900,amps:4}})
  expect(aliasInput.element.value).toBe('主轴转速')
  await aliasInput.trigger('blur');await flushPromises()
  expect(wrapper.find('[aria-label="批量分组"]').exists()).toBe(false)
  expect(workspace.signals.rpm).toMatchObject({alias:'主轴转速',group:'motor'})
  await wrapper.get('[aria-label="采样点 rpm"]').trigger('click');await flushPromises()
  expect(workspace.signals.rpm.renderMode).toBe('points')
  expect(workspace.signals.rpm.emphasis).toBe(true)
  expect(wrapper.text()).not.toContain('新增波形区')
  expect(wrapper.find('.signal-settings').exists()).toBe(false)
  expect(wrapper.find('.group-heading .name-text').element.tagName).toBe('SPAN')
  expect(wrapper.find('[aria-label="分组 rpm"]').exists()).toBe(false)
  await wrapper.get('[placeholder="分组名称"]').setValue('电流')
  await wrapper.get('[placeholder="分组名称"]').trigger('keydown', {key:'Enter'});await flushPromises()
  expect(workspace.groups.at(-1).name).toBe('电流')
  expect(workspace.signals.amps).toBeUndefined()
  const handle=wrapper.get('[aria-label="移动 rpm 到分组"]')
  Object.assign(handle.element,{setPointerCapture:vi.fn(),hasPointerCapture:()=>true,releasePointerCapture:vi.fn()})
  const destination=wrapper.findAll('.selected-groups > section').at(-1)!.element
  Object.defineProperty(document,'elementFromPoint',{configurable:true,value:vi.fn(()=>destination)})
  await handle.trigger('pointerdown',{button:0,pointerId:1,clientX:10,clientY:10})
  await handle.trigger('pointermove',{pointerId:1,clientX:30,clientY:40})
  expect(wrapper.find('.drop-target').exists()).toBe(true)
  await handle.trigger('pointerup',{pointerId:1,clientX:30,clientY:40});await flushPromises()
  expect(workspace.signals.rpm.group).toBe(workspace.groups.at(-1).id)
  expect(wrapper.find('.drop-target').exists()).toBe(false)
  const movedHandle=wrapper.get('[aria-label="移动 rpm 到分组"]')
  Object.assign(movedHandle.element,{setPointerCapture:vi.fn(),hasPointerCapture:()=>true,releasePointerCapture:vi.fn()})
  Object.defineProperty(document,'elementFromPoint',{configurable:true,value:vi.fn(()=>wrapper.find('.selected-groups > section').element)})
  const savedGroup=workspace.signals.rpm.group
  await movedHandle.trigger('pointerdown',{button:0,pointerId:2,clientX:10,clientY:10})
  await movedHandle.trigger('pointermove',{pointerId:2,clientX:30,clientY:40})
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))
  await movedHandle.trigger('pointerup',{pointerId:2,clientX:30,clientY:40});await flushPromises()
  expect(workspace.signals.rpm.group).toBe(savedGroup)
  Object.defineProperty(document,'elementFromPoint',{configurable:true,value:vi.fn(()=>document.body)})
  await movedHandle.trigger('pointerdown',{button:0,pointerId:3,clientX:10,clientY:10})
  await movedHandle.trigger('pointerup',{pointerId:3,clientX:200,clientY:200});await flushPromises()
  expect(workspace.signals.rpm.group).toBe(savedGroup)
  delete (document as any).elementFromPoint
  expect(fetch.mock.calls.every(([url])=>String(url).endsWith('/workspace'))).toBe(true)
  wrapper.unmount()
})
it('only checks a group when every member is sampled and toggles the group in one request', async () => {
  const workspace = {version:2,groups:[{id:'main',name:'Drive'}],panes:[{id:'main'}],signals:{}}
  vi.stubGlobal('fetch', vi.fn(async () => ({ok:true,json:async()=>({workspace,revision:'1'})})))
  const setSampling = vi.fn(async () => {})
  const wrapper = mount(SelectedSignals,{props:{paths:['a','b'],values:{},disabledSampling:new Set(['b']),setSampling}})
  await flushPromises()
  const group = wrapper.get<HTMLInputElement>('[aria-label="采集整组 Drive"]')
  expect(group.element.checked).toBe(false)
  expect(group.element.indeterminate).toBe(false)
  expect(wrapper.text()).toContain('1/2')
  await group.setValue(true)
  expect(setSampling).toHaveBeenLastCalledWith(['a','b'],true)
  await wrapper.setProps({disabledSampling:new Set<string>()})
  expect(group.element.checked).toBe(true)
  await group.setValue(false)
  expect(setSampling).toHaveBeenLastCalledWith(['a','b'],false)
  await wrapper.setProps({disabledSampling:new Set(['a','b'])})
  expect(group.element.checked).toBe(false)
  await wrapper.get('[aria-label="采集 b"]').setValue(true)
  expect(setSampling).toHaveBeenLastCalledWith(['b'],true)
  wrapper.unmount()
})
it('keeps current presentation on failed save and exposes a reload path',async()=>{
  const prefs=useWatchWorkspace()
  vi.stubGlobal('fetch',vi.fn(async()=>({ok:false,json:async()=>({detail:'Workspace changed in another window'})})))
  const before=JSON.stringify(prefs.workspace.value)
  await prefs.setStyle(['rpm'],{alias:'不可覆盖'})
  expect(JSON.stringify(prefs.workspace.value)).toBe(before)
  expect(prefs.error.value).toContain('another window')
})


it('serializes rapid display edits and retains both changes with fresh revisions', async()=>{
  const prefs=useWatchWorkspace()
  let revision=0
  let workspace:any={version:2,defaultGroup:'main',groups:[{id:'main',name:'默认分组',collapsed:false,height:200}],panes:[{id:'main',name:'默认分组',height:200}],signals:{}}
  let release: (()=>void)|undefined
  vi.stubGlobal('fetch',vi.fn(async (_url:any,init?:RequestInit)=>{
    if(init){
      const body=JSON.parse(String(init.body))
      expect(body.revision).toBe(String(revision))
      if(revision===0) await new Promise<void>(resolve=>{release=resolve})
      workspace=body.workspace;revision++
    }
    return {ok:true,json:async()=>({workspace:structuredClone(workspace),revision:String(revision)})}
  }))
  await prefs.load()
  const first=prefs.setStyle(['rpm'],{alias:'中文速度'})
  const second=prefs.setStyle(['rpm'],{renderMode:'points'})
  await flushPromises()
  expect(revision).toBe(0)
  release!()
  expect(await first).toBe(true)
  expect(await second).toBe(true)
  expect(revision).toBe(2)
  expect(prefs.style('rpm')).toMatchObject({alias:'中文速度',renderMode:'points'})
  expect(prefs.busy.value).toBe(false)
})

it('moves a row within a mixed group, persists its order and leaves acquisition untouched', async () => {
  let workspace: any = { version: 2, groups: [{ id: 'main', name: 'Main' }], panes: [{ id: 'main' }], signals: {} }
  let writes = 0
  const request = vi.fn(async (url: string, options?: RequestInit) => {
    expect(url).toMatch(/superwatch\/workspace$/)
    if (options?.method === 'PUT') {
      workspace = JSON.parse(String(options.body)).workspace
      writes++
    }
    return { ok: true, json: async () => ({ workspace, revision: String(writes) }) }
  })
  vi.stubGlobal('fetch', request)
  const props = { paths: ['motor', 'GPIO.IDR', 'speed'], values: { motor: 33 }, disabledSampling: new Set(['GPIO.IDR']) }
  const wrapper = mount(SelectedSignals, { props })
  await flushPromises()
  const handle = wrapper.get('[data-watch-path="GPIO.IDR"] .drag-handle')
  Object.assign(handle.element, {setPointerCapture: vi.fn(), hasPointerCapture: () => true, releasePointerCapture: vi.fn()})
  const target = wrapper.get('[data-watch-path="motor"]').element
  vi.spyOn(target, 'getBoundingClientRect').mockReturnValue({top: 50, height: 20} as DOMRect)
  Object.defineProperty(document, 'elementFromPoint', {configurable: true, value: () => target})
  await handle.trigger('pointerdown', {button: 0, pointerId: 8, clientX: 10, clientY: 90})
  await handle.trigger('pointermove', {pointerId: 8, clientX: 10, clientY: 51})
  expect(wrapper.get('.insert-before').attributes('data-watch-path')).toBe('motor')
  await handle.trigger('pointerup', {pointerId: 8, clientX: 10, clientY: 51})
  await flushPromises()
  expect(writes).toBe(1)
  wrapper.unmount()
  const reopened = mount(SelectedSignals, {props})
  await flushPromises()
  expect(reopened.findAll('[data-watch-path]').map(el => el.attributes('data-watch-path'))).toEqual(['GPIO.IDR','motor','speed'])
  expect(reopened.get<HTMLInputElement>('[aria-label="采集 GPIO.IDR"]').element.checked).toBe(false)
  reopened.unmount()
})
