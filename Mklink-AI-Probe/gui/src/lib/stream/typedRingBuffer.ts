import { SampleCadence, TIME_GAP } from '../../../../mklink/static/sample_cadence.js'

export interface VisibleRangeDestination {
  readonly times: Float64Array
  readonly values: Float32Array
}

export interface RingBufferSnapshot {
  readonly times: number[]
  readonly channels: number[][]
}

export interface TypedRingBufferSnapshot {
  readonly times: Float64Array
  readonly values: Float32Array
  readonly boundaries: Uint8Array
}

export interface NumericEnvelopeSelection {
  readonly logicalIndices: Uint32Array
  readonly channelOffsets: Uint32Array
  readonly pointCount: number
  readonly candidateSampleCount: number
  readonly segmentIds?: Uint32Array
  readonly timing?: {
    readonly thresholdMs: number
    readonly maxIntervalMs: number | null
    readonly intervalCount: number
    readonly gapCount: number
    readonly emptyIntervals: number[]
    readonly columns: Uint8Array
  }
}

function allocateBuckets(slots: number) {
  return {
    minIndices: new Int32Array(slots), maxIndices: new Int32Array(slots),
    minValues: new Float64Array(slots), maxValues: new Float64Array(slots),
  }
}

/**
 * Fixed-capacity, sample-major storage.
 *
 * `values[slot * channelCount + channel]` stores one channel value for a
 * sample. The backing arrays are allocated exactly once and oldest samples
 * are overwritten after the buffer fills.
 */
export class TypedRingBuffer {
  readonly timestamps: Float64Array
  readonly boundaries: Uint8Array
  readonly values: Float32Array
  readonly capacity: number
  readonly channelCount: number

  // Absolute row ordinals also identify intervals with sampling disabled.
  private appended = 0
  private inactive = new Map<string, { end: number; values: Float32Array }>()
  private startSlot = 0
  private sampleCount = 0
  private buckets?: ReturnType<typeof allocateBuckets>

  constructor(capacity: number, channelCount: number) {
    if (!Number.isInteger(capacity) || capacity <= 0) {
      throw new RangeError('capacity must be a positive integer')
    }
    if (!Number.isInteger(channelCount) || channelCount <= 0) {
      throw new RangeError('channelCount must be a positive integer')
    }
    this.capacity = capacity
    this.channelCount = channelCount
    this.timestamps = new Float64Array(capacity)
    this.boundaries = new Uint8Array(capacity)
    this.values = new Float32Array(capacity * channelCount)
  }

  get length(): number {
    return this.sampleCount
  }

  /** Allocate a new capacity while retaining the newest samples in order. */
  resized(capacity: number): TypedRingBuffer {
    if (capacity === this.capacity) return this
    const next = new TypedRingBuffer(capacity, this.channelCount)
    const first = Math.max(0, this.sampleCount - capacity)
    for (let logical = first; logical < this.sampleCount; logical++) {
      const slot = (this.startSlot + logical) % this.capacity
      const offset = slot * this.channelCount
      next.append(this.timestamps[slot], this.values.subarray(offset, offset + this.channelCount), this.boundaries[slot])
    }
    next.appended = this.appended
    next.inactive = new Map(this.inactive)
    return next
  }

  remapChannels(indices: number[], previous: string[], names: string[]): TypedRingBuffer {
    if (indices.length === this.channelCount && indices.every((source, i) => source === i)) return this
    const next = new TypedRingBuffer(this.capacity, indices.length)
    const first = this.appended - this.sampleCount
    const retained = new Map(this.inactive)
    for (const [name, lane] of retained) if (lane.end <= first) retained.delete(name)

    const restored = names.map(name => retained.get(name))
    for (const name of names) retained.delete(name)
    const budget = 16 * 1024 * 1024 // Float32 elements, 64 MiB across inactive signals
    let used = Array.from(retained.values()).reduce((sum, lane) => sum + lane.values.length, 0)
    previous.forEach((name, channel) => {
      if (names.includes(name) || !this.sampleCount) return
      const count = Math.min(this.sampleCount, budget)
      while (used + count > budget || retained.size >= 64) {
        const oldest = retained.entries().next().value
        if (!oldest) break
        used -= oldest[1].values.length
        retained.delete(oldest[0])
      }
      const values = new Float32Array(count)
      for (let i = 0; i < count; i++) values[i] = this.valueAt(this.sampleCount - count + i, channel)
      retained.set(name, { end: this.appended, values })
      used += count
    })
    const row = new Float32Array(indices.length)
    for (let i = 0; i < this.sampleCount; i++) {
      const slot = (this.startSlot + i) % this.capacity
      for (let c = 0; c < indices.length; c++) {
        const lane = restored[c]
        const index = lane ? first + i - (lane.end - lane.values.length) : -1
        row[c] = lane && index >= 0 && index < lane.values.length ? lane.values[index] : this.valueAt(i, indices[c])
      }
      next.append(this.timestamps[slot], row, this.boundaries[slot])
    }
    next.appended = this.appended
    next.inactive = retained
    return next
  }

  /** Independent bounded history for navigating a paused display. */
  frozenCopy(): TypedRingBuffer {
    const next = new TypedRingBuffer(Math.max(1, this.sampleCount), this.channelCount)
    const firstCount = Math.min(this.sampleCount, this.capacity - this.startSlot)
    next.timestamps.set(this.timestamps.subarray(this.startSlot, this.startSlot + firstCount))
    next.boundaries.set(this.boundaries.subarray(this.startSlot, this.startSlot + firstCount))
    next.values.set(this.values.subarray(this.startSlot * this.channelCount, (this.startSlot + firstCount) * this.channelCount))
    const remaining = this.sampleCount - firstCount
    next.timestamps.set(this.timestamps.subarray(0, remaining), firstCount)
    next.boundaries.set(this.boundaries.subarray(0, remaining), firstCount)
    next.values.set(this.values.subarray(0, remaining * this.channelCount), firstCount * this.channelCount)
    next.appended = this.appended
    next.inactive = new Map(this.inactive)
    next.sampleCount = this.sampleCount
    return next
  }

  timeAt(logicalIndex: number): number {
    if (!Number.isInteger(logicalIndex) || logicalIndex < 0 || logicalIndex >= this.sampleCount) {
      return Number.NaN
    }
    return this.timestamps[(this.startSlot + logicalIndex) % this.capacity]
  }

  valueAt(logicalIndex: number, channel: number): number {
    if (
      !Number.isInteger(logicalIndex) || logicalIndex < 0 || logicalIndex >= this.sampleCount
      || !Number.isInteger(channel) || channel < 0 || channel >= this.channelCount
    ) {
      return Number.NaN
    }
    const slot = (this.startSlot + logicalIndex) % this.capacity
    return this.values[slot * this.channelCount + channel]
  }

  append(timestamp: number, channels: Float32Array, boundary = 0): void {
    if (channels.length !== this.channelCount) {
      throw new RangeError(`expected ${this.channelCount} channel values`)
    }
    const slot = this.sampleCount < this.capacity
      ? (this.startSlot + this.sampleCount) % this.capacity
      : this.startSlot
    if (this.sampleCount < this.capacity) {
      this.sampleCount += 1
    } else {
      this.startSlot = (this.startSlot + 1) % this.capacity
    }
    this.appended++
    this.timestamps[slot] = timestamp
    this.boundaries[slot] = boundary
    this.values.set(channels, slot * this.channelCount)
  }

  private ownsStorage(buffer: ArrayBufferLike): boolean {
    return buffer === this.timestamps.buffer || buffer === this.values.buffer || buffer === this.boundaries.buffer
  }

  /** Append sample-major values: sample 0 channels, then sample 1 channels. */
  appendBatch(timestamps: Float64Array, sampleMajorValues: Float32Array, boundaries?: Uint8Array, cadence?: SampleCadence, requestedPeriod = 0): void {
    if (sampleMajorValues.length !== timestamps.length * this.channelCount) {
      throw new RangeError('sample-major values must contain channelCount values per timestamp')
    }
    if (boundaries && boundaries.length !== timestamps.length) throw new RangeError('Boundary count does not match samples')
    const count = timestamps.length
    if (!count) return
    if (count === 1) {
      this.append(timestamps[0], sampleMajorValues,
        (boundaries?.[0] ?? 0) | (cadence?.observe(timestamps[0], requestedPeriod) ? TIME_GAP : 0))
      return
    }
    const slot = (this.startSlot + this.sampleCount) % this.capacity
    // Most decoder batches fit in one span. Keep sequential semantics for
    // wrapped or aliased inputs and observers that can inspect the ring.
    if (slot + count <= this.capacity
      && (!cadence || (cadence.observe === SampleCadence.prototype.observe && !Object.isFrozen(cadence)))
      && !this.ownsStorage(timestamps.buffer) && !this.ownsStorage(sampleMajorValues.buffer)
      && (!boundaries || !this.ownsStorage(boundaries.buffer))) {
      this.timestamps.set(timestamps, slot)
      this.values.set(sampleMajorValues, slot * this.channelCount)
      if (boundaries) this.boundaries.set(boundaries, slot)
      else this.boundaries.fill(0, slot, slot + count)
      if (cadence) {
        for (let i = 0; i < count; i++) {
          if (cadence.observe(timestamps[i], requestedPeriod)) this.boundaries[slot + i] |= TIME_GAP
        }
      }
      this.appended += count
      this.sampleCount = Math.min(this.capacity, this.sampleCount + count)
      if (this.sampleCount === this.capacity) this.startSlot = (slot + count) % this.capacity
      return
    }
    for (let sample = 0; sample < timestamps.length; sample += 1) {
      const offset = sample * this.channelCount
      this.append(
        timestamps[sample],
        sampleMajorValues.subarray(offset, offset + this.channelCount),
        (boundaries?.[sample] ?? 0) | (cadence?.observe(timestamps[sample], requestedPeriod) ? TIME_GAP : 0),
      )
    }
  }

  visibleRangeLength(start: number, end: number): number {
    let count = 0
    for (let logical = 0; logical < this.sampleCount; logical += 1) {
      const slot = (this.startSlot + logical) % this.capacity
      const timestamp = this.timestamps[slot]
      if (timestamp >= start && timestamp <= end) count += 1
    }
    return count
  }

  copyVisibleRange(
    start: number,
    end: number,
    destination: VisibleRangeDestination,
  ): number {
    let count = 0
    for (let logical = 0; logical < this.sampleCount; logical += 1) {
      const slot = (this.startSlot + logical) % this.capacity
      const timestamp = this.timestamps[slot]
      if (timestamp < start || timestamp > end) continue
      if (
        count >= destination.times.length
        || (count + 1) * this.channelCount > destination.values.length
      ) {
        throw new RangeError('destination is too small for visible range')
      }
      destination.times[count] = timestamp
      const sourceOffset = slot * this.channelCount
      destination.values.set(
        this.values.subarray(sourceOffset, sourceOffset + this.channelCount),
        count * this.channelCount,
      )
      count += 1
    }
    return count
  }

  private lowerBound(target: number): number {
    let low = 0
    let high = this.sampleCount
    while (low < high) {
      const middle = (low + high) >>> 1
      if (this.timeAt(middle) < target) low = middle + 1
      else high = middle
    }
    return low
  }

  private upperBound(target: number): number {
    let low = 0
    let high = this.sampleCount
    while (low < high) {
      const middle = (low + high) >>> 1
      if (this.timeAt(middle) <= target) low = middle + 1
      else high = middle
    }
    return low
  }

  selectMinMaxEnvelope(start: number, end: number, pixelWidth: number, transforms?: Array<(value: number) => number>, gapThresholdMs?: number): NumericEnvelopeSelection {
    if (
      !Number.isFinite(start) || !Number.isFinite(end) || end < start
      || !Number.isSafeInteger(pixelWidth) || pixelWidth <= 0
    ) {
      throw new RangeError('visible range or pixel width is invalid')
    }
    if (gapThresholdMs !== undefined && (!Number.isFinite(gapThresholdMs) || gapThresholdMs <= 0)) {
      throw new RangeError('gap threshold must be finite and positive')
    }
    const first = this.lowerBound(start)
    const afterLast = this.upperBound(end)
    const candidateSampleCount = afterLast - first
    const bucketSlots = pixelWidth * this.channelCount
    // Only the temporary extrema are reusable. The caller can retain or
    // transfer every array in the result, and transforms may reenter here.
    const buckets = this.buckets?.minIndices.length === bucketSlots ? this.buckets : allocateBuckets(bucketSlots)
    this.buckets = undefined
    const { minIndices, maxIndices, minValues, maxValues } = buckets
    minIndices.fill(-1)
    maxIndices.fill(-1)
    minValues.fill(Number.POSITIVE_INFINITY)
    maxValues.fill(Number.NEGATIVE_INFINITY)
    const span = end > start ? end - start : 1
    const timing = gapThresholdMs === undefined ? undefined : {
      thresholdMs: gapThresholdMs, maxIntervalMs: null as number | null,
      intervalCount: 0, gapCount: 0, emptyIntervals: [] as number[], columns: new Uint8Array(pixelWidth),
    }
    const gapStarts: number[] | undefined = timing ? [] : undefined
    let previousTime = first > 0 ? this.timeAt(first - 1) : Number.NaN
    // Inspect original neighbours, never distances between decimated points.
    // Boundary-spanning intervals count even when the viewport is entirely
    // inside a gap. Pixel coverage is bounded; the exact count is independent.
    const inspectInterval = (previous: number, timestamp: number, logical: number, slot: number): void => {
      if (!timing || !Number.isFinite(previous) || timestamp <= start || previous >= end || end <= start) return
      const interval = timestamp - previous
      if (!(interval > 0)) return
      timing.intervalCount++
      if (interval > (timing.maxIntervalMs ?? 0)) timing.maxIntervalMs = interval
      const reason = this.boundaries[slot]
      if (!reason) return
      gapStarts!.push(logical)
      timing.emptyIntervals.push(previous, timestamp)
      // Unknown wire continuity breaks the line, but does not claim lost
      // samples. Elapsed time alone never paints a loss region.
      if (!(reason & 1)) return
      timing.gapCount++
      const left = Math.max(0, Math.floor((Math.max(start, previous) - start) / span * pixelWidth))
      const right = Math.min(pixelWidth, Math.max(left + 1, Math.ceil((Math.min(end, timestamp) - start) / span * pixelWidth)))
      timing.columns.fill(1, left, right)
    }

    // The viewport is already bounded in logical order. Walk physical slots
    // once, sharing the same row offset across channels in the drawing hot path.
    let slot = (this.startSlot + first) % this.capacity
    for (let logical = first; logical < afterLast; logical += 1) {
      const timestamp = this.timestamps[slot]
      const valueOffset = slot * this.channelCount
      if (timing) inspectInterval(previousTime, timestamp, logical, slot)
      if (++slot === this.capacity) slot = 0
      previousTime = timestamp
      const relative = Math.max(0, Math.min(span, timestamp - start))
      const bucket = Math.min(pixelWidth - 1, Math.floor(relative / span * pixelWidth))
      for (let channel = 0; channel < this.channelCount; channel += 1) {
        const bucketIndex = channel * pixelWidth + bucket
        const raw = this.values[valueOffset + channel]
        const value = transforms?.[channel] ? transforms[channel](raw) : raw
        if (!Number.isFinite(value)) continue
        if (minIndices[bucketIndex] < 0 || value < minValues[bucketIndex]) {
          minIndices[bucketIndex] = logical
          minValues[bucketIndex] = value
        }
        if (maxIndices[bucketIndex] < 0 || value > maxValues[bucketIndex]) {
          maxIndices[bucketIndex] = logical
          maxValues[bucketIndex] = value
        }
      }
    }
    if (timing && afterLast < this.sampleCount) inspectInterval(previousTime, this.timestamps[slot], afterLast, slot)

    const logicalIndices = new Uint32Array(pixelWidth * this.channelCount * 2)
    const segmentIds = timing ? new Uint32Array(logicalIndices.length) : undefined
    const channelOffsets = new Uint32Array(this.channelCount + 1)
    let pointCount = 0
    for (let channel = 0; channel < this.channelCount; channel += 1) {
      channelOffsets[channel] = pointCount
      for (let pixel = 0; pixel < pixelWidth; pixel += 1) {
        const bucketIndex = channel * pixelWidth + pixel
        const minimum = minIndices[bucketIndex]
        const maximum = maxIndices[bucketIndex]
        if (minimum < 0) continue
        if (minimum <= maximum) {
          logicalIndices[pointCount++] = minimum
          if (maximum !== minimum) {
            logicalIndices[pointCount++] = maximum
          }
        } else {
          logicalIndices[pointCount++] = maximum
          logicalIndices[pointCount++] = minimum
        }
      }
    }
    // Selected indices are ordered per channel. Walk gap starts only after
    // decimation, keeping timing work out of the per-sample/channel loop.
    if (segmentIds) {
      for (let channel = 0; channel < this.channelCount; channel++) {
        let gap = 0
        const until = channel + 1 < this.channelCount ? channelOffsets[channel + 1]! : pointCount
        for (let point = channelOffsets[channel]!; point < until; point++) {
          while (gap < gapStarts!.length && gapStarts![gap]! <= logicalIndices[point]!) gap++
          segmentIds[point] = gap
        }
      }
    }
    channelOffsets[this.channelCount] = pointCount
    // Retain at most one typical viewport (24 bytes per slot, 1.5 MiB max).
    if (bucketSlots <= 65536) this.buckets = buckets
    return { logicalIndices, channelOffsets, pointCount, candidateSampleCount,
      ...(timing ? { timing, segmentIds: segmentIds!.subarray(0, pointCount) } : {}) }
  }

  /** Test/debug helper. Rendering code must use copyVisibleRange instead. */
  snapshot(): RingBufferSnapshot {
    const times = new Array<number>(this.sampleCount)
    const channels = Array.from(
      { length: this.channelCount },
      () => new Array<number>(this.sampleCount),
    )
    for (let logical = 0; logical < this.sampleCount; logical += 1) {
      const slot = (this.startSlot + logical) % this.capacity
      times[logical] = this.timestamps[slot]
      for (let channel = 0; channel < this.channelCount; channel += 1) {
        channels[channel][logical] = this.values[slot * this.channelCount + channel]
      }
    }
    return { times, channels }
  }

  /** Copy retained history in logical order for an explicit export request. */
  copyAll(): TypedRingBufferSnapshot {
    const times = new Float64Array(this.sampleCount)
    const values = new Float32Array(this.sampleCount * this.channelCount)
    const boundaries = new Uint8Array(this.sampleCount)
    // At most two contiguous spans, even when the history has wrapped.
    let slot = this.startSlot
    for (let offset = 0; offset < this.sampleCount; slot = 0) {
      const length = Math.min(this.capacity - slot, this.sampleCount - offset)
      times.set(this.timestamps.subarray(slot, slot + length), offset)
      boundaries.set(this.boundaries.subarray(slot, slot + length), offset)
      values.set(this.values.subarray(slot * this.channelCount, (slot + length) * this.channelCount), offset * this.channelCount)
      offset += length
    }
    return { times, values, boundaries }
  }

  reset(): void {
    this.inactive.clear()
    this.appended = 0
    this.startSlot = 0
    this.sampleCount = 0
  }
}
