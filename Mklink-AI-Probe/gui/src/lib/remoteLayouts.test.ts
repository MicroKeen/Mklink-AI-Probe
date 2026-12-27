import { expect, it } from 'vitest'
import { createRemoteLayouts } from './remoteLayouts'
import { addPanel } from './workbenchLayout'

it('keeps current and named layouts in one remote document only', () => {
  const window = createRemoteLayouts()
  const layout = window.load()
  addPanel(layout, { type: 'rtt', title: 'Console', channel: 0 })
  expect(window.save(layout).revision).toBe(1)
  expect(window.save(layout, 'Bench', 0).revision).toBe(1)
  layout.panels.length = 0
  expect(window.load().panels[0]?.title).toBe('Console')
  const copy = window.load('Bench')
  copy.panels[0]!.title = 'Changed'
  expect(window.load('Bench').panels[0]?.title).toBe('Console')
  expect(window.search('ben').layouts).toMatchObject([{ name: 'Bench', panel_count: 1 }])
  expect(() => window.save(copy, 'Bench', 0)).toThrow()
  expect(window.save(copy, 'Bench', 1).revision).toBe(2)
  expect(() => window.save(layout)).toThrow()
  const other = createRemoteLayouts()
  expect(other.load().panels).toEqual([])
  expect(other.search('').layouts).toEqual([])
  expect(() => other.load('Bench')).toThrow()
})

it('does not restore local-only panels in a remote layout', () => {
  const window = createRemoteLayouts()
  const layout = window.load()
  addPanel(layout, { type: 'serial', title: 'Local port', port: 'TEST' })
  expect(() => window.save(layout)).toThrow()
  expect(window.load().revision).toBe(0)
})
