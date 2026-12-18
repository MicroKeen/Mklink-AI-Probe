import { describe, expect, it } from 'vitest'
import { TypedRingBuffer } from './typedRingBuffer'
import { SampleCadence, TIME_GAP } from '../../../../mklink/static/sample_cadence.js'

describe('TypedRingBuffer', () => {
  it('matches individual appends at capacity, across wraps and with oversized batches', () => {
    const ring = new TypedRingBuffer(7, 3)
    const expected = new TypedRingBuffer(7, 3)
    const cadence = new SampleCadence()
    const reference = new SampleCadence()
    let time = 0
    for (const count of [7, 0, 3, 4, 1, 7, 19, 1, 2, 5]) {
      const times = Float64Array.from({ length: count }, (_, i) => time += i === 2 ? 30 : 1)
      const values = Float32Array.from({ length: count * 3 }, (_, i) => time + i / 4)
      const markers = Uint8Array.from({ length: count }, (_, i) => i % 4)
      const original = markers.slice()
      ring.appendBatch(times, values, markers, cadence, 1)
      times.forEach((t, i) => {
        const gap = reference.observe(t, 1) ? TIME_GAP : 0
        expected.append(t, values.subarray(i * 3, i * 3 + 3), original[i] | gap)
      })
      expect(markers).toEqual(original)
      expect(ring.copyAll()).toEqual(expected.copyAll())
    }
  })

  it('clears old flags on overwrite and preserves overlapping source order', () => {
    const ring = new TypedRingBuffer(4, 1)
    ring.appendBatch(Float64Array.of(1, 2, 3, 4), Float32Array.of(1, 2, 3, 4), Uint8Array.of(3, 1, 2, 3))
    ring.appendBatch(Float64Array.of(5, 6), Float32Array.of(5, 6))
    ring.appendBatch(Float64Array.of(7, 8), ring.values.subarray(1, 3))
    expect(ring.copyAll().values).toEqual(Float32Array.of(5, 6, 6, 6))
    expect(ring.copyAll().boundaries).toEqual(new Uint8Array(4))
  })

  it('commits only the prefix observed before a custom cadence failure', () => {
    const ring = new TypedRingBuffer(4, 1)
    const cadence = { observe(t: number) {
      if (t === 3) throw new Error('interrupted')
      return false
    } }
    expect(() => ring.appendBatch(Float64Array.of(1, 2, 3), Float32Array.of(1, 2, 3), undefined, cadence))
      .toThrow('interrupted')
    expect(ring.snapshot()).toEqual({ times: [1, 2], channels: [[1, 2]] })
    const frozen = Object.freeze(new SampleCadence())
    ring.appendBatch(Float64Array.of(3, 4), Float32Array.of(3, 4))
    expect(() => ring.appendBatch(Float64Array.of(3, 4), Float32Array.of(3, 4), undefined, frozen)).toThrow()
    expect(ring.snapshot()).toEqual({ times: [1, 2, 3, 4], channels: [[1, 2, 3, 4]] })
  })

  it('restores only retained rows after wrap, resize and a paused display', () => {
    const ring = new TypedRingBuffer(3, 2)
    ring.appendBatch(Float64Array.of(0, 1, 2), Float32Array.of(10, 20, 11, 21, 12, 22))
    const active = ring.remapChannels([1], ['A', 'B'], ['B'])
    const frozen = active.frozenCopy()
    active.append(3, Float32Array.of(23))
    const resumed = active.resized(5).remapChannels([-1, 0], ['B'], ['A', 'B'])
    expect([0, 1, 2].map(i => resumed.valueAt(i, 0))).toEqual([11, 12, NaN])
    const paused = frozen.remapChannels([-1, 0], ['B'], ['A', 'B'])
    expect([0, 1, 2].map(i => paused.valueAt(i, 0))).toEqual([10, 11, 12])
  })

  it('never infers loss from elapsed time and distinguishes unknown continuity', () => {
    const ring = new TypedRingBuffer(5, 1)
    ring.appendBatch(Float64Array.of(0, 9, 10), Float32Array.of(0, 1, 0), Uint8Array.of(0, 0, 2))
    const selected = ring.selectMinMaxEnvelope(0, 10, 10, undefined, .020)
    expect(selected.timing?.gapCount).toBe(0)
    expect([...selected.timing!.columns]).toEqual(Array(10).fill(0))
    expect([...selected.segmentIds!]).toEqual([0, 0, 1])
  })
  it('marks raw gaps even when extrema in one pixel hide intermediate samples', () => {
    const ring = new TypedRingBuffer(8, 2)
    ring.appendBatch(Float64Array.of(0, .007, .053, .060), Float32Array.of(0, 3, 0, 2, 1, 1, 0, 0), Uint8Array.of(0, 0, 1, 0))
    const before = ring.snapshot()
    const selected = ring.selectMinMaxEnvelope(0, .060, 1, undefined, .020)
    expect(selected.timing?.maxIntervalMs).toBeCloseTo(.046, 9)
    expect(selected.timing).toMatchObject({ intervalCount: 3, gapCount: 1 })
    expect(Array.from(selected.timing!.columns)).toEqual([1])
    expect(Array.from(selected.segmentIds!)).toEqual([0, 1, 0, 1])
    expect(ring.snapshot()).toEqual(before)
  })

  it('does not mistake min/max decimation or a rounded exact threshold for gaps', () => {
    const ring = new TypedRingBuffer(1000, 1)
    for (let i = 0; i < 1000; i++) ring.append(1000000 + i * .020, Float32Array.of(i))
    const selected = ring.selectMinMaxEnvelope(1000000, 1000020, 2, undefined, .020)
    expect(selected.timing).toMatchObject({ intervalCount: 999, gapCount: 0 })
    expect(selected.timing?.maxIntervalMs).toBeCloseTo(.020, 7)
    expect(Array.from(selected.segmentIds!)).toEqual([0, 0, 0, 0])
    expect(Array.from(selected.timing!.columns)).toEqual([0, 0])
  })

  it('reports a gap spanning an empty viewport after ring wrap and resize', () => {
    const ring = new TypedRingBuffer(3, 1)
    ring.appendBatch(Float64Array.of(0, .007, .014), Float32Array.of(0, 1, 0))
    ring.appendBatch(Float64Array.of(.060, .067), Float32Array.of(1, 0), Uint8Array.of(1, 0))
    for (const source of [ring, ring.resized(8), ring.frozenCopy()]) {
      const selected = source.selectMinMaxEnvelope(.020, .050, 10, undefined, .020)
      expect(selected.candidateSampleCount).toBe(0)
      expect(selected.timing).toMatchObject({ intervalCount: 1, gapCount: 1 })
      expect(selected.timing?.maxIntervalMs).toBeCloseTo(.046, 9)
      expect(Array.from(selected.timing!.columns)).toEqual(Array(10).fill(1))
    }
    expect(ring.selectMinMaxEnvelope(.060, .067, 10, undefined, .020).timing?.gapCount).toBe(0)
    expect(ring.selectMinMaxEnvelope(1, 2, 10, undefined, .020).timing?.maxIntervalMs).toBeNull()
  })

  it('bounds gap shading and segments by pixels regardless of gap count', () => {
    const ring = new TypedRingBuffer(10000, 1)
    for (let i = 0; i < 10000; i++) ring.append(i, Float32Array.of(i % 2), 1)
    const selected = ring.selectMinMaxEnvelope(0, 9999, 8, undefined, .020)
    expect(selected.timing?.gapCount).toBe(9999)
    expect(selected.timing?.columns.byteLength).toBe(8)
    expect(selected.segmentIds!.length).toBeLessThanOrEqual(16)
    expect(ring.selectMinMaxEnvelope(0, 9999, 8).timing).toBeUndefined()
    expect(() => ring.selectMinMaxEnvelope(0, 1, 8, undefined, NaN)).toThrow(/threshold/)
  })

  it('resizes wrapped multi-channel history without restoring evicted samples', () => {
    const ring = new TypedRingBuffer(3, 2)
    for (let i = 1; i <= 5; i++) ring.append(i, Float32Array.of(i, -i))
    const smaller = ring.resized(2)
    expect(smaller.snapshot()).toEqual({ times: [4, 5], channels: [[4, 5], [-4, -5]] })
    expect(smaller.timestamps.byteLength + smaller.values.byteLength).toBe(32)
    const larger = smaller.resized(6)
    expect(larger.snapshot()).toEqual(smaller.snapshot())
    larger.append(6, Float32Array.of(6, -6))
    expect(larger.snapshot()).toEqual({ times: [4, 5, 6], channels: [[4, 5, 6], [-4, -5, -6]] })
    expect(ring.length).toBe(3)
    expect(larger.resized(6)).toBe(larger)
    for (const capacity of [0, -1, 1.5, NaN]) expect(() => ring.resized(capacity)).toThrow()
  })

  it('overwrites the oldest sample while keeping fixed typed-array storage', () => {
    const buffer = new TypedRingBuffer(3, 1)
    const timestamps = buffer.timestamps
    const values = buffer.values

    buffer.append(1, Float32Array.of(10))
    buffer.append(2, Float32Array.of(20))
    buffer.append(3, Float32Array.of(30))
    buffer.append(4, Float32Array.of(40))

    expect(buffer.snapshot()).toEqual({ times: [2, 3, 4], channels: [[20, 30, 40]] })
    expect(buffer.timestamps).toBe(timestamps)
    expect(buffer.values).toBe(values)
    expect(buffer.capacity).toBe(3)
  })

  it('stores sample-major multi-channel input without crossing channel boundaries', () => {
    const buffer = new TypedRingBuffer(3, 2)

    buffer.appendBatch(
      Float64Array.of(10, 20),
      Float32Array.of(1, 101, 2, 102),
    )

    expect(buffer.snapshot()).toEqual({
      times: [10, 20],
      channels: [[1, 2], [101, 102]],
    })
  })

  it('copies only the requested visible range into caller-owned typed arrays', () => {
    const buffer = new TypedRingBuffer(5, 2)
    buffer.appendBatch(
      Float64Array.of(1, 2, 3, 4, 5),
      Float32Array.of(10, 100, 20, 200, 30, 300, 40, 400, 50, 500),
    )
    const destination = {
      times: new Float64Array(4),
      values: new Float32Array(8),
    }

    const copied = buffer.copyVisibleRange(2, 4, destination)

    expect(copied).toBe(3)
    expect(Array.from(destination.times.slice(0, copied))).toEqual([2, 3, 4])
    expect(Array.from(destination.values.slice(0, copied * 2))).toEqual([
      20, 200, 30, 300, 40, 400,
    ])
    expect(buffer.visibleRangeLength(2, 4)).toBe(3)
  })

  it('validates configuration, sample layout, and destination capacity', () => {
    expect(() => new TypedRingBuffer(0, 1)).toThrow(/capacity/)
    expect(() => new TypedRingBuffer(2, 0)).toThrow(/channel/)

    const buffer = new TypedRingBuffer(2, 2)
    expect(() => buffer.append(1, Float32Array.of(1))).toThrow(/channel/)
    expect(() => buffer.appendBatch(Float64Array.of(1, 2), Float32Array.of(1, 2)))
      .toThrow(/sample-major/)
    buffer.appendBatch(Float64Array.of(1, 2), Float32Array.of(1, 2, 3, 4))
    expect(() => buffer.copyVisibleRange(0, 10, {
      times: new Float64Array(1),
      values: new Float32Array(2),
    })).toThrow(/destination/)
  })

  it('selects per-channel min/max points with one bounded shared logical index set', () => {
    const buffer = new TypedRingBuffer(10, 2)
    buffer.appendBatch(
      Float64Array.from({ length: 10 }, (_, index) => index),
      Float32Array.from({ length: 20 }, (_, index) => {
        const sample = Math.floor(index / 2)
        const channel = index % 2
        if (channel === 0 && sample === 1) return 100
        if (channel === 0 && sample === 2) return -100
        if (channel === 1 && sample === 6) return 200
        if (channel === 1 && sample === 8) return -200
        return sample
      }),
    )

    const selected = buffer.selectMinMaxEnvelope(0, 9, 2)
    const indices = Array.from(selected.logicalIndices.slice(0, selected.pointCount))
    const offsets = Array.from(selected.channelOffsets)

    expect(selected.candidateSampleCount).toBe(10)
    expect(selected.pointCount).toBeLessThanOrEqual(2 * 2 * 2)
    expect(offsets).toHaveLength(3)
    expect(indices.slice(offsets[0], offsets[1])).toEqual(expect.arrayContaining([1, 2]))
    expect(indices.slice(offsets[1], offsets[2])).toEqual(expect.arrayContaining([6, 8]))
  })

  it('resets extrema without reusing output arrays across pans, resizes or nested selections', () => {
    const ring = new TypedRingBuffer(4, 1)
    ring.appendBatch(Float64Array.of(1, 2, 3, 4, 5), Float32Array.of(0, 30, -20, 10, 50))
    const first = ring.selectMinMaxEnvelope(2, 5, 1, undefined, 1)
    expect(Array.from(first.logicalIndices)).toEqual([1, 3])
    expect(ring.selectMinMaxEnvelope(6, 7, 1).pointCount).toBe(0)
    const nested = ring.selectMinMaxEnvelope(2, 5, 1, [value => {
      ring.selectMinMaxEnvelope(4, 4, 1)
      return -value
    }])
    expect(Array.from(nested.logicalIndices)).toEqual([1, 3])
    expect(ring.selectMinMaxEnvelope(3, 4, 5).pointCount).toBe(2)
    const last = ring.selectMinMaxEnvelope(2, 3, 1, undefined, 1)
    expect(Array.from(last.logicalIndices)).toEqual([0, 1])
    expect(last.timing!.columns).not.toBe(first.timing!.columns)
    expect(Array.from(first.logicalIndices)).toEqual([1, 3])
  })

  it('uses logical-order binary search and remains bounded after wrap', () => {
    const buffer = new TypedRingBuffer(5, 1)
    buffer.appendBatch(
      Float64Array.of(1, 2, 3, 4, 5, 6, 7),
      Float32Array.of(1, 2, 3, 40, -50, 6, 7),
    )

    const selected = buffer.selectMinMaxEnvelope(4, 7, 1)
    const indices = Array.from(selected.logicalIndices.slice(0, selected.pointCount))

    expect(selected.candidateSampleCount).toBe(4)
    expect(selected.pointCount).toBeLessThanOrEqual(2)
    expect(indices.map(index => buffer.valueAt(index, 0))).toEqual([40, -50])
  })
})
