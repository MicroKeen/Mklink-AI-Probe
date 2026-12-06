import { describe, expect, it } from 'vitest'
import { fitWatchSections } from './useWatchSectionSizes'

describe('SuperWatch section height allocation', () => {
  it('keeps manual heights and gives the remaining space to search', () => {
    const result = fitWatchSections(700, { signals: false, all: false }, { signals: 250 })
    expect(result.sizes).toEqual({ signals: 250, all: 444 })
    expect(result.resizable).toEqual(['signals'])
  })
  it('fits oversized preferences without losing a usable search viewport', () => {
    const result = fitWatchSections(400, { signals: false, all: false }, { signals: 1000 })
    expect(result.sizes.signals).toBeGreaterThanOrEqual(80)
    expect(result.sizes.all).toBeGreaterThanOrEqual(180)
    expect(Object.values(result.sizes).reduce((a, b) => a + b, 6)).toBe(400)
  })
  it('lets the outer region scroll when even minimum sizes do not fit', () => {
    const result = fitWatchSections(200, { signals: false, all: false }, { signals: 300 })
    expect(result.sizes).toEqual({ signals: 80, all: 180 })
  })
  it('allows a standalone split to grow past the card while keeping the catalog reachable by scrolling', () => {
    const result = fitWatchSections(362, { signals: false, all: false }, { signals: 450 }, true)
    expect(result.sizes).toEqual({ signals: 450, all: 180 })
  })
  it('reclaims folded space and leaves a divider only between open sections', () => {
    expect(fitWatchSections(700, { signals: true, all: false }, { signals: 250 }))
      .toEqual({ sizes: { signals: 34, all: 666 }, resizable: [] })
    expect(fitWatchSections(700, { signals: false, all: true }, { signals: 250 }))
      .toEqual({ sizes: { signals: 666, all: 34 }, resizable: [] })
  })
})
