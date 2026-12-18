import { describe, it, expect } from 'vitest'
import { parseDisplay, needsCollapse } from './useDisplayLayout'

describe('presentation settings', () => {
  it('ignores invalid layout values, malformed storage and non-display keys', () => {
    expect(parseDisplay('{')).toEqual(parseDisplay(null))
    expect(parseDisplay('null')).toEqual(parseDisplay(null))
    expect(parseDisplay(JSON.stringify({ scale:1, interval:1, density:'compact', signals:'closed', dashboard:'hidden', linkTime:'true', catalogReset:-1 })))
      .toEqual({ density:'compact', scale:100, navigation:'auto', dashboard:'auto', signals:'closed', linkTime:false, catalogReset:0 })
    expect(parseDisplay(JSON.stringify({ scale:125, navigation:'open', linkTime:true })))
      .toMatchObject({ scale:125, navigation:'open', linkTime:true })
  })
  it('provides a 32px gap between hide and reveal thresholds', () => {
    let folded = false
    expect([920, 850, 849, 850, 860, 881, 882, 870].map(width => folded = needsCollapse(width,850,folded)))
      .toEqual([false,false,true,true,true,true,false,false])
  })
})
