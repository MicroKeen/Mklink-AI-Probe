import {
  decodeFrame, RTT_RAW_UTF8_LINES, RTT_TERMINAL_UTF8, SERIAL_RX_BYTES, SERIAL_TX_BYTES,
  StreamType, SUPERWATCH_METADATA_JSON,
  SUPERWATCH_SAMPLE_MAJOR_FLOAT32, SUPERWATCH_TIMESTAMPED_FLOAT32, SUPERWATCH_CONTINUITY_FLOAT32, SUPERWATCH_LATEST_FLOAT64,
  WAVEFORM_SAMPLE_MAJOR_FLOAT32, type StreamFrame,
} from '../lib/stream/protocol'
import { signalFormula } from '../lib/signalFormula'
import { TypedRingBuffer } from '../lib/stream/typedRingBuffer'
import { SystemViewDurations } from '../lib/stream/systemViewDurations'
import {
  safeTickDifference,
  SystemViewEventRing,
  SystemViewIntervalRing,
} from '../lib/stream/systemViewRing'

import { SampleCadence } from '../../../mklink/static/sample_cadence.js'
import { SerialLineFramer } from '../lib/stream/serialLineFramer'

export type DecoderMode = 'default' | 'serial-log' | 'serial-terminal'

export type WorkerInput =
  | {
      type: 'configure'
      capacity: number
      channelCount: number
      decoderMode?: DecoderMode
      waveformSummaryOnly?: boolean
    }
  | {
      type: 'frame'
      buffer: ArrayBuffer
      connectionGeneration: number
      frameTicket: number
    }
  | { type: 'visible-range'; requestId: number; start: number; end: number; pixelWidth: number; formulas?: string[]; gapThresholdMs?: number; summaryIntervalMs?: number }
  | { type: 'waveform-detail'; enabled: boolean }
  | { type: 'waveform-capacity'; capacity: number; requestId?: number }
  | { type: 'history-snapshot'; requestId: number }
  | { type: 'waveform-freeze'; frozen: boolean }
  | { type: 'serial-port'; port: string }
  | { type: 'reset' }

export interface StreamTelemetry {
  readonly type: 'telemetry'
  readonly acceptedFrames: number
  readonly acceptedConnectionGeneration: number | null
  readonly acceptedFrameTicket: number | null
  readonly bufferedSamples: number
  readonly transportDroppedBatches: number
  readonly backendDroppedBatches: number
  readonly backendDroppedItems: number
  readonly backendDroppedBytes: number
  readonly lastSequence: bigint | null
}

export type WorkerOutput =
  | { type: 'waveform-capacity-result'; requestId: number; capacity: number; error?: string }
  | { type: 'channels'; channelCount: number }
  | StreamTelemetry
  | {
      type: 'rtt-lines'
      sequence: bigint
      lines: Array<{ timestampNs: bigint; level: 'raw' | 'data' | 'warning' | 'error'; text: string }>
    }
  | {
      type: 'superwatch-metadata'
      continuing?: boolean
      historyChannels?: Record<string, unknown>[]
      version: number
      channels: Array<Record<string, unknown> & { name: string }>
    }
  | {
      type: 'waveform-batch'
      sequence: bigint
      timestampNs: bigint
      itemCount: number
      channelCount: number
      layout: 'sample-major-float32'
      bufferStartMs: number | null
      bufferEndMs: number | null
      values: ArrayBuffer
      times: ArrayBuffer
    }
  | {
      type: 'waveform-summary'
      sequence: bigint
      timestampNs: bigint
      collectedItemCount: number
      bufferedItemCount: number
      channelCount: number
      bufferStartMs: number | null
      bufferEndMs: number | null
      latestTimeMs: number
      exactLatestValues?: number[]
      latestValues: ArrayBuffer
    }
  | {
      type: 'history-snapshot'
      requestId: number
      names: string[]
      boundaries: ArrayBuffer
      itemCount: number
      channelCount: number
      times: ArrayBuffer
      values: ArrayBuffer
    }
  | {
      type: 'render-envelope'
      mode: 'min-max-v1'
      timestampKind: 'sample-milliseconds'
      requestId: number
      pixelWidth: number
      channelCount: number
      pointCount: number
      candidateSampleCount: number
      sampleTiming?: {
        thresholdMs: number
        maxIntervalMs: number | null
        intervalCount: number
        gapCount: number
        startMs: number
        endMs: number
        emptyIntervals?: Float64Array
        columns: ArrayBuffer
        segmentIds: ArrayBuffer
      }
      frozenStartMs?: number
      frozenEndMs?: number
      channelOffsets: ArrayBuffer
      times: ArrayBuffer
      timeIndices: ArrayBuffer
      values: ArrayBuffer
    }
  | {
      type: 'error'
      code: 'INVALID_CONFIG' | 'NOT_CONFIGURED' | 'INVALID_FRAME' | 'INVALID_RANGE'
      message: string
      connectionGeneration?: number
      frameTicket?: number
    }
  | {
      type: 'systemview-visible'
      requestId: number
      intervalCount: number
      candidateIntervalCount: number
      eventCount: number
      latestTime: number
      tickOrigin: bigint
      taskIds: ArrayBuffer
      contextTypes: ArrayBuffer
      starts: ArrayBuffer
      ends: ArrayBuffer
      startTicks: ArrayBuffer
      endTicks: ArrayBuffer
      events: SystemViewEvent[]
      contexts: SystemViewContextSummary[]
    }
  | { type: 'rtt-terminal'; sequence: bigint; text: string }
  | {
      type: 'serial-lines'
      port: string
      session: string
      sequence: bigint
      lines: Array<{
        timestampNs: bigint
        direction: 'RX' | 'TX'
        rawHex: string
        ascii: string
        continuesPrevious?: boolean
      }>
    }
  | { type: 'serial-terminal'; sequence: bigint; text: string; port: string; session: string }

export interface SystemViewContextSummary {
  id: number
  type: number
  priority?: number
  stackBase?: number
  stackSize?: number
  count: number
  totalTicks: number
  minTicks: number
  p25Ticks: number
  p50Ticks: number
  p75Ticks: number
  maxTicks: number
}

export interface SystemViewEvent {
  kind: string
  task_id?: number
  isr_id?: number
  t_ticks?: bigint
  t_ticks_exact?: string
  t_relative?: number
  t_us?: number
  cpu_delta_us?: number
  prio?: number
  cause?: number
  event_id?: number
  stack_base?: number
  stack_size?: number
  duration_ticks?: number
}

const CONTEXT_TASK = 1
const CONTEXT_ISR = 2
const CONTEXT_SCHEDULER = 3
const CONTEXT_IDLE = 4

interface ActiveSystemViewContext {
  type: number
  id: number
  tick: bigint
  openingEvent?: SystemViewEvent
}

interface SystemViewContextMetadata {
  type: number
  id: number
  priority?: number
  stackBase?: number
  stackSize?: number
}

const SYSTEMVIEW_RECORD_SIZE = 48
const MAX_WAVEFORM_CHANNELS = 64
const RTT_LINE_HEADER_SIZE = 13
const RTT_LEVEL_NAMES = ['raw', 'data', 'warning', 'error'] as const
const SYSTEMVIEW_HAS_TICKS = 0x01
const SYSTEMVIEW_HAS_TIME_US = 0x02
const SYSTEMVIEW_HAS_DELTA_US = 0x04
const SYSTEMVIEW_KIND_NAMES: Record<number, string> = {
  1: 'overflow', 2: 'isr_enter', 3: 'isr_exit', 4: 'task_start_exec',
  5: 'task_stop_exec', 6: 'task_start_ready', 7: 'task_stop_ready',
  8: 'task_create', 9: 'task_info', 10: 'trace_start', 11: 'trace_stop',
  12: 'systime_cycles', 13: 'systime_us', 14: 'sysdesc', 15: 'user_start',
  16: 'user_stop', 17: 'idle', 18: 'isr_to_scheduler', 19: 'timer_enter',
  20: 'timer_exit', 21: 'stack_info', 22: 'moduledesc', 24: 'init',
  23: 'raw',
  25: 'name_resource', 26: 'print_formatted', 27: 'nummodules',
  28: 'end_call', 29: 'task_terminate',
}

type PostOutput = (message: WorkerOutput, transfer?: Transferable[]) => void

interface BackendDrops {
  dropped_batches?: unknown
  dropped_items?: unknown
  dropped_bytes?: unknown
}

function nonNegativeInteger(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value
    : null
}

export class StreamDecoder {
  private readonly post: PostOutput
  private ring: TypedRingBuffer | null = null
  private frozenRing: TypedRingBuffer | null = null
  private exactSampleTimes: boolean | null = null
  private nextSampleOrdinal: bigint | null = null
  private frozenExactSampleTimes: boolean | null = null
  private lastDataSequence: bigint | null = null
  private transportDroppedBatches = 0
  private backendDroppedBatches = 0
  private backendDroppedItems = 0
  private backendDroppedBytes = 0
  private acceptedFrames = 0
  private systemViewMode = false
  private systemViewEvents: SystemViewEventRing<SystemViewEvent> | null = null
  private systemViewIntervals: SystemViewIntervalRing | null = null
  private currentContext: ActiveSystemViewContext | null = null
  private suspendedContexts: Array<{ type: number; id: number }> = []
  private systemViewContextCatalog = new Map<string, SystemViewContextMetadata>()
  private systemViewDurations = new Map<string, SystemViewDurations>()
  private tickOrigin: bigint | null = null
  private latestSystemViewTick = 0n
  private systemViewSummaryCache: SystemViewContextSummary[] | null = null
  private systemViewSummaryAt = Number.NEGATIVE_INFINITY
  private lastNumericTimestampMs: number | null = null
  private lastNumericSpacingMs: number | null = null
  private timeIndexScratch: Int32Array | null = null
  private historyChannels: (Record<string, unknown> & { name: string })[] = []
  private sampleCadence = new SampleCadence()
  private requestedPeriodMs = 0
  private superwatchMetadataVersion = 0
  private rebindBoundary = false
  private superwatchMetadataSignature: string | null = null
  private activeConnectionGeneration: number | null = null
  private decoderMode: DecoderMode = 'default'
  private configuredCapacity = 0
  private waveformSummaryOnly = false
  private serialPort = ''
  private serialSource = ''
  private serialDecoder = new TextDecoder('utf-8')
  private serialLineFramer = new SerialLineFramer()
  private serialBufferedItems = 0

  constructor(post: PostOutput) {
    this.post = post
  }

  handle(message: WorkerInput): void {
    switch (message.type) {
      case 'configure':
        this.configure(
          message.capacity,
          message.channelCount,
          message.decoderMode ?? 'default',
          message.waveformSummaryOnly === true,
        )
        break
      case 'frame':
        this.receiveFrame(
          message.buffer,
          message.connectionGeneration,
          message.frameTicket,
        )
        break
      case 'visible-range':
        this.visibleRange(message)
        break
      case 'waveform-detail':
        this.waveformSummaryOnly = !message.enabled
        break
      case 'waveform-freeze':
        if (!message.frozen) {
          this.frozenRing = null
          this.frozenExactSampleTimes = null
        } else if (!this.frozenRing && this.ring && !this.systemViewMode) {
          this.frozenRing = this.ring.frozenCopy()
          this.frozenExactSampleTimes = this.exactSampleTimes
        }
        break
      case 'waveform-capacity':
        try {
          if (!this.ring || this.systemViewMode || this.decoderMode !== 'default') {
            throw new RangeError('waveform capacity requires a numeric decoder')
          }
          if (!Number.isInteger(message.capacity) || message.capacity < 2 || message.capacity > 1_000_000) {
            throw new RangeError('waveform capacity must be an integer between 2 and 1000000')
          }
          if (message.capacity !== this.ring.capacity) {
            const nextRing = this.ring.resized(message.capacity)
            const nextScratch = new Int32Array(message.capacity)
            this.ring = nextRing
            this.timeIndexScratch = nextScratch
            this.configuredCapacity = message.capacity
          }
          this.post(this.telemetry())
          if (message.requestId !== undefined) this.post({ type: 'waveform-capacity-result', requestId: message.requestId, capacity: this.ring.capacity })
        } catch (error) {
          if (message.requestId !== undefined) this.post({ type: 'waveform-capacity-result', requestId: message.requestId, capacity: this.ring?.capacity ?? 0, error: error instanceof Error ? error.message : String(error) })
          else this.error('INVALID_CONFIG', error)
        }
        break
      case 'history-snapshot':
        this.historySnapshot(message.requestId)
        break
      case 'serial-port':
        if (this.serialPort !== message.port) {
          this.serialPort = message.port
          this.serialSource = ''
          this.serialDecoder = new TextDecoder('utf-8')
          this.serialLineFramer = new SerialLineFramer()
          this.serialBufferedItems = 0
        }
        break
      case 'reset':
        this.reset()
        break
    }
  }

  private configure(
    capacity: number,
    channelCount: number,
    decoderMode: DecoderMode,
    waveformSummaryOnly: boolean,
  ): void {
    try {
      if (!['default', 'serial-log', 'serial-terminal'].includes(decoderMode)) {
        throw new RangeError('unsupported decoder mode')
      }
      const ring = new TypedRingBuffer(capacity, channelCount)
      const scratch = new Int32Array(capacity)
      this.ring = ring
      this.frozenRing = null
      this.exactSampleTimes = null
      this.nextSampleOrdinal = null
      this.frozenExactSampleTimes = null
      this.configuredCapacity = capacity
      this.decoderMode = decoderMode
      this.waveformSummaryOnly = waveformSummaryOnly
      this.timeIndexScratch = scratch
      this.systemViewEvents = null
      this.systemViewIntervals = null
      this.systemViewMode = false
      this.currentContext = null
      this.suspendedContexts = []
      this.systemViewContextCatalog.clear()
      this.systemViewDurations.clear()
      this.systemViewSummaryCache = null
      this.systemViewSummaryAt = Number.NEGATIVE_INFINITY
      this.tickOrigin = null
      this.latestSystemViewTick = 0n
      this.lastNumericTimestampMs = null
      this.lastNumericSpacingMs = null
      this.superwatchMetadataVersion = 0
      this.historyChannels = []
      this.superwatchMetadataSignature = null
      this.activeConnectionGeneration = null
      this.clearTelemetry()
      this.post({ type: 'channels', channelCount })
      this.post(this.telemetry())
    } catch (error) {
      this.error('INVALID_CONFIG', error)
    }
  }

  private receiveFrame(
    buffer: ArrayBuffer,
    connectionGeneration: number,
    frameTicket: number,
  ): void {
    if (!this.ring) {
      this.post({ type: 'error', code: 'NOT_CONFIGURED', message: 'configure the worker before frames' })
      return
    }
    try {
      if (
        !Number.isSafeInteger(connectionGeneration)
        || connectionGeneration <= 0
        || !Number.isSafeInteger(frameTicket)
        || frameTicket <= 0
      ) {
        throw new RangeError('frame connection generation and ticket must be positive integers')
      }
      if (
        this.activeConnectionGeneration !== null
        && connectionGeneration < this.activeConnectionGeneration
      ) {
        throw new RangeError('frame belongs to a stale connection generation')
      }
      if (
        this.activeConnectionGeneration === null
        || connectionGeneration > this.activeConnectionGeneration
      ) {
        this.resetSession()
        this.activeConnectionGeneration = connectionGeneration
      }
      const decoded = decodeFrame(buffer)
      if (decoded.streamType === StreamType.CONTROL) {
        this.updateBackendDrops(decoded.payload)
      } else if (decoded.streamType === StreamType.SYSTEMVIEW) {
        this.appendSystemViewFrame(decoded.sequence, decoded.itemCount, decoded.payload)
      } else if (decoded.streamType === StreamType.WAVEFORM) {
        this.acceptWaveformFrame(decoded)
      } else if (decoded.streamType === StreamType.RTT_RAW) {
        this.acceptRttRawFrame(decoded)
      } else if (decoded.streamType === StreamType.SUPERWATCH) {
        this.acceptSuperWatchFrame(decoded)
      } else if (decoded.streamType === StreamType.SERIAL) {
        this.acceptSerialFrame(decoded)
      } else {
        throw new RangeError('unsupported stream frame type')
      }
      this.acceptedFrames += 1
      this.post(this.telemetry(connectionGeneration, frameTicket))
    } catch (error) {
      this.error('INVALID_FRAME', error, connectionGeneration, frameTicket)
    }
  }

  private requireNextSequence(sequence: bigint, label: string): void {
    if (sequence <= 0n || (this.lastDataSequence !== null && sequence <= this.lastDataSequence)) {
      throw new RangeError(`${label} sequence must increase strictly`)
    }
  }

  private commitSequence(sequence: bigint): void {
    if (this.lastDataSequence !== null && sequence > this.lastDataSequence + 1n) {
      this.transportDroppedBatches += Number(sequence - this.lastDataSequence - 1n)
    }
    this.lastDataSequence = sequence
  }

  private acceptRttRawFrame(decoded: StreamFrame): void {
    this.requireNextSequence(decoded.sequence, 'RTT_RAW')
    if (decoded.flags === RTT_TERMINAL_UTF8) {
      if (decoded.itemCount !== 1 || decoded.payload.byteLength === 0) {
        throw new RangeError('RTT terminal payload must contain one non-empty UTF-8 chunk')
      }
      const text = new TextDecoder('utf-8', { fatal: true }).decode(decoded.payload)
      this.commitSequence(decoded.sequence)
      this.post({ type: 'rtt-terminal', sequence: decoded.sequence, text })
      return
    }
    if (decoded.flags !== RTT_RAW_UTF8_LINES) {
      throw new RangeError('RTT_RAW payload has unsupported flags')
    }
    const bytes = new Uint8Array(decoded.payload)
    const view = new DataView(decoded.payload)
    const decoder = new TextDecoder('utf-8', { fatal: true })
    const lines: Array<{
      timestampNs: bigint; level: 'raw' | 'data' | 'warning' | 'error'; text: string
    }> = []
    let offset = 0
    for (let index = 0; index < decoded.itemCount; index++) {
      if (bytes.byteLength - offset < RTT_LINE_HEADER_SIZE) {
        throw new RangeError('truncated RTT line metadata')
      }
      const timestampNs = view.getBigUint64(offset, true)
      const level = RTT_LEVEL_NAMES[view.getUint8(offset + 8)]
      const length = view.getUint32(offset + 9, true)
      offset += RTT_LINE_HEADER_SIZE
      if (!level || length > bytes.byteLength - offset) {
        throw new RangeError('invalid RTT line metadata')
      }
      const text = decoder.decode(bytes.subarray(offset, offset + length))
      offset += length
      lines.push({ timestampNs, level, text })
    }
    if (offset !== bytes.byteLength) throw new RangeError('RTT line payload has trailing bytes')
    this.commitSequence(decoded.sequence)
    this.post({ type: 'rtt-lines', sequence: decoded.sequence, lines })
  }

  private acceptSerialFrame(decoded: StreamFrame): void {
    this.requireNextSequence(decoded.sequence, 'Serial')
    if (decoded.flags !== SERIAL_RX_BYTES && decoded.flags !== SERIAL_TX_BYTES) {
      throw new RangeError('Serial payload has unsupported flags')
    }
    const payload = new Uint8Array(decoded.payload)
    const end = 17 + (payload[16] ?? 0)
    if (payload.length < 18 || !payload[16] || decoded.itemCount !== payload.length - end
        || decoded.itemCount <= 0 || decoded.itemCount > 4096) {
      throw new RangeError('Serial source and byte count are invalid')
    }
    const port = new TextDecoder('utf-8', { fatal: true }).decode(payload.subarray(17, end))
    const session = Array.from(payload.subarray(0, 16), value => value.toString(16).padStart(2, '0')).join('')
    const direction = decoded.flags === SERIAL_RX_BYTES ? 'RX' : 'TX'
    const bytes = payload.subarray(end)
    this.commitSequence(decoded.sequence)
    if (port !== this.serialPort) return
    if (session !== this.serialSource) {
      this.serialSource = session
      this.serialDecoder = new TextDecoder('utf-8')
      this.serialLineFramer = new SerialLineFramer()
      this.serialBufferedItems = 0
    }

    if (this.decoderMode === 'serial-terminal') {
      this.serialBufferedItems = Math.min(
        this.configuredCapacity,
        this.serialBufferedItems + bytes.byteLength,
      )
      if (direction === 'RX') {
        const text = this.serialDecoder.decode(bytes, { stream: true })
        if (text) this.post({ type: 'serial-terminal', sequence: decoded.sequence, text, port, session })
      }
      return
    }
    if (this.decoderMode !== 'serial-log') {
      throw new RangeError('Serial frames require a serial decoder mode')
    }

    // Publish incomplete lines now and extend them when later transport chunks arrive.
    const lines = this.serialLineFramer.frame(bytes, direction).map(fragment => ({
      ...this.serialLine(decoded.timestampNs, direction, fragment.bytes),
      continuesPrevious: fragment.continuesPrevious,
    }))
    this.serialBufferedItems = Math.min(this.configuredCapacity, this.serialBufferedItems + 1)
    this.post({ type: 'serial-lines', sequence: decoded.sequence, lines, port, session })
  }

  private serialLine(
    timestampNs: bigint,
    direction: 'RX' | 'TX',
    bytes: Uint8Array,
  ): { timestampNs: bigint; direction: 'RX' | 'TX'; rawHex: string; ascii: string } {
    let rawHex = ''
    for (const byte of bytes) rawHex += byte.toString(16).padStart(2, '0').toUpperCase()
    return {
      timestampNs,
      direction,
      rawHex,
      ascii: direction === 'RX'
        ? this.serialDecoder.decode(bytes, { stream: true })
        : new TextDecoder('utf-8').decode(bytes),
    }
  }

  private acceptSuperWatchFrame(decoded: StreamFrame): void {
    this.requireNextSequence(decoded.sequence, 'SuperWatch')
    if (decoded.flags === SUPERWATCH_METADATA_JSON) {
      if (decoded.itemCount !== 0) throw new RangeError('SuperWatch metadata item count must be zero')
      const document = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(decoded.payload)) as {
        version?: unknown; channels?: unknown; continues_from?: unknown; sample_period_ms?: number
      }
      if (!Number.isSafeInteger(document.version) || (document.version as number) <= 0
        || !Array.isArray(document.channels) || document.channels.length > MAX_WAVEFORM_CHANNELS) {
        throw new RangeError('invalid SuperWatch metadata')
      }
      const names = new Set<string>()
      const channels = document.channels.map(channel => {
        if (!channel || typeof channel !== 'object' || Array.isArray(channel)) {
          throw new TypeError('SuperWatch channel metadata must be objects')
        }
        const clone = { ...(channel as Record<string, unknown>) }
        if (typeof clone.name !== 'string' || !clone.name.trim() || names.has(clone.name)) {
          throw new RangeError('SuperWatch channel names must be unique non-empty strings')
        }
        names.add(clone.name)
        return clone as Record<string, unknown> & { name: string }
      })
      const version = document.version as number
      const signature = JSON.stringify(channels)
      if (version < this.superwatchMetadataVersion || (
        version === this.superwatchMetadataVersion
        && signature !== this.superwatchMetadataSignature
      )) {
        throw new RangeError('stale or conflicting SuperWatch metadata')
      }
      this.requestedPeriodMs = Number.isFinite(document.sample_period_ms) ? Math.max(0, document.sample_period_ms!) : 0
      if (version === this.superwatchMetadataVersion) {
        this.commitSequence(decoded.sequence)
        this.post({ type: 'superwatch-metadata', version, channels, ...(!channels.length ? {historyChannels: this.historyChannels} : {}) })
        return
      }
      const currentRing = this.ring as TypedRingBuffer
      const continuing = this.superwatchMetadataSignature !== null && document.continues_from === this.superwatchMetadataVersion
      // With every channel unchecked there are no wire samples. Keep the last
      // display layout navigable until the next selection or acquisition epoch.
      const display = continuing && !channels.length ? this.historyChannels : channels
      const nextCount = Math.max(1, display.length)
      if (continuing) {
        const previous = this.historyChannels
        const indices = display.length ? display.map(ch => previous.findIndex(old => old.name === ch.name)) : [-1]
        const oldNames = previous.map(ch => ch.name)
        const newNames = display.map(ch => ch.name)
        this.ring = currentRing.remapChannels(indices, oldNames, newNames)
        this.frozenRing = this.frozenRing?.remapChannels(indices, oldNames, newNames) ?? null
      } else {
        this.ring = new TypedRingBuffer(currentRing.capacity, nextCount)
        this.frozenRing = null
        this.exactSampleTimes = null
        this.frozenExactSampleTimes = null
        this.nextSampleOrdinal = null
        this.lastNumericTimestampMs = null
        this.lastNumericSpacingMs = null
      }
      this.sampleCadence = new SampleCadence()
      this.historyChannels = display
      this.rebindBoundary = continuing
      this.superwatchMetadataVersion = version
      this.superwatchMetadataSignature = signature
      this.commitSequence(decoded.sequence)
      if (nextCount !== currentRing.channelCount) this.post({ type: 'channels', channelCount: nextCount })
      this.post({ type: 'superwatch-metadata', version, channels, ...(!channels.length ? {historyChannels: display} : {}), ...(continuing ? { continuing: true } : {}) })
      return
    }
    const hasLatest = Boolean(decoded.flags & SUPERWATCH_LATEST_FLOAT64)
    const layout = decoded.flags & ~SUPERWATCH_LATEST_FLOAT64
    const continuity = layout === SUPERWATCH_CONTINUITY_FLOAT32
    const timestamped = continuity || layout === SUPERWATCH_TIMESTAMPED_FLOAT32
    if ((!timestamped && layout !== SUPERWATCH_SAMPLE_MAJOR_FLOAT32) || this.superwatchMetadataVersion <= 0
      || this.superwatchMetadataSignature === '[]') {
      throw new RangeError('SuperWatch samples require current metadata and sample-major Float32')
    }
    const ring = this.ring as TypedRingBuffer
    const timeBytes = timestamped ? decoded.itemCount * Float64Array.BYTES_PER_ELEMENT : 0
    const view = new DataView(decoded.payload)
    if (continuity && view.byteLength < 16) throw new RangeError('Truncated SuperWatch continuity header')
    const prefixBytes = continuity ? 16 : 0
    const firstOrdinal = continuity ? view.getBigUint64(0, true) : null
    const markerCount = continuity ? view.getUint32(8, true) : 0
    const dataBytes = timeBytes + decoded.itemCount * ring.channelCount * Float32Array.BYTES_PER_ELEMENT
    const expectedBytes = prefixBytes + dataBytes + markerCount * 8
    const tailBytes = hasLatest ? ring.channelCount * 8 : 0
    if (decoded.itemCount <= 0 || decoded.payload.byteLength !== expectedBytes + tailBytes) {
      throw new RangeError('SuperWatch payload does not match metadata channel alignment')
    }
    const exactLatestValues = hasLatest ? Array.from({ length: ring.channelCount }, (_, index) => view.getFloat64(expectedBytes + index * 8, true)) : undefined
    if (exactLatestValues && !exactLatestValues.every(Number.isFinite)) throw new RangeError('Invalid SuperWatch latest values')
    const boundaries = continuity || this.rebindBoundary ? new Uint8Array(decoded.itemCount) : undefined
    if (continuity) {
      if (view.getUint32(12, true) !== 0 || markerCount > decoded.itemCount
        || (this.nextSampleOrdinal !== null && firstOrdinal! < this.nextSampleOrdinal)) {
        throw new RangeError('Invalid SuperWatch sample ordinal or boundaries')
      }
      let previousIndex = -1
      for (let marker = 0; marker < markerCount; marker++) {
        const at = prefixBytes + dataBytes + marker * 8
        const index = view.getUint32(at, true), reason = view.getUint32(at + 4, true)
        if (index <= previousIndex || index >= decoded.itemCount || reason < 1 || reason > 3) {
          throw new RangeError('Invalid SuperWatch boundary marker')
        }
        boundaries![index] = reason
        previousIndex = index
      }
      // A missing data ordinal proves loss for THIS subscriber. Metadata and
      // CONTROL sequence numbers do not identify missing sample records.
      if (this.nextSampleOrdinal !== null && firstOrdinal! > this.nextSampleOrdinal) boundaries![0] |= 1
    }
    // Live plots consume these views synchronously. Full batch subscribers
    // need separate, tightly packed buffers for the two transferable arrays.
    const values = new Float32Array(decoded.payload, prefixBytes + timeBytes, decoded.itemCount * ring.channelCount)
    for (let index = 0; index < values.length; index++) {
      if (!Number.isFinite(values[index])) throw new RangeError('SuperWatch samples must be finite')
    }
    const timestampMs = Number(decoded.timestampNs) / 1_000_000
    if (!Number.isFinite(timestampMs)) throw new RangeError('SuperWatch timestamp is outside numeric range')
    let timing: { times: Float64Array; lastTimestamp: number | null; spacing: number | null }
    if (timestamped) {
      const times = new Float64Array(decoded.payload, prefixBytes, decoded.itemCount)
      let previous = this.lastNumericTimestampMs ?? -Infinity
      for (const time of times) {
        if (!Number.isFinite(time) || time < 0 || time <= previous) {
          throw new RangeError('SuperWatch device sample times must increase strictly')
        }
        previous = time
      }
      timing = { times, lastTimestamp: previous, spacing: null }
    } else {
      // Compatibility with older backends that do not carry sample timestamps.
      timing = this.buildMonotonicTimes(timestampMs, decoded.itemCount)
    }
    if (this.rebindBoundary && boundaries) boundaries[0] |= 2
    this.rebindBoundary = false
    if (!timestamped) this.sampleCadence = new SampleCadence()
    ring.appendBatch(timing.times, values, boundaries, timestamped ? this.sampleCadence : undefined, this.requestedPeriodMs)
    this.nextSampleOrdinal = firstOrdinal === null ? null : firstOrdinal + BigInt(decoded.itemCount)
    this.exactSampleTimes = (this.exactSampleTimes ?? true) && timestamped
    this.lastNumericTimestampMs = timing.lastTimestamp
    this.lastNumericSpacingMs = timing.spacing
    this.commitSequence(decoded.sequence)
    this.postWaveformSummary(
      decoded.sequence,
      timestamped ? BigInt(Math.round(timing.lastTimestamp! * 1_000_000)) : decoded.timestampNs,
      decoded.itemCount,
      ring, exactLatestValues,
    )
    if (this.waveformSummaryOnly) return
    const output: Extract<WorkerOutput, { type: 'waveform-batch' }> = {
      type: 'waveform-batch', sequence: decoded.sequence,
      timestampNs: timestamped ? BigInt(Math.round(timing.lastTimestamp! * 1_000_000)) : decoded.timestampNs,
      itemCount: decoded.itemCount,
      channelCount: ring.channelCount, layout: 'sample-major-float32',
      bufferStartMs: ring.length ? ring.timeAt(0) : null,
      bufferEndMs: ring.length ? ring.timeAt(ring.length - 1) : null,
      values: values.byteLength === decoded.payload.byteLength ? decoded.payload : values.slice().buffer,
      times: timestamped ? timing.times.slice().buffer : timing.times.buffer as ArrayBuffer,
    }
    this.post(output, [output.values, output.times])
  }

  private postWaveformSummary(
    sequence: bigint,
    timestampNs: bigint,
    collectedItemCount: number,
    ring: TypedRingBuffer,
    exactLatestValues?: number[],
  ): void {
    if (collectedItemCount <= 0 || ring.length <= 0) return
    const latestTimeMs = ring.timeAt(ring.length - 1)
    const latestValues = new Float32Array(ring.channelCount)
    for (let channel = 0; channel < ring.channelCount; channel += 1) {
      latestValues[channel] = ring.valueAt(ring.length - 1, channel)
    }
    const output: Extract<WorkerOutput, { type: 'waveform-summary' }> = {
      type: 'waveform-summary',
      sequence,
      timestampNs,
      collectedItemCount,
      bufferedItemCount: ring.length,
      channelCount: ring.channelCount,
      bufferStartMs: ring.timeAt(0),
      bufferEndMs: latestTimeMs,
      latestTimeMs,
      latestValues: latestValues.buffer,
      exactLatestValues,
    }
    this.post(output, [output.latestValues])
  }

  private historySnapshot(requestId: number): void {
    const ring = this.frozenRing ?? this.ring
    if (!ring) {
      this.post({ type: 'history-snapshot', requestId, itemCount: 0, channelCount: 0, names: [],
        times: new ArrayBuffer(0), values: new ArrayBuffer(0), boundaries: new ArrayBuffer(0) })
      return
    }
    if (!Number.isSafeInteger(requestId) || requestId <= 0) {
      this.post({ type: 'error', code: 'INVALID_RANGE', message: 'history request id is invalid' })
      return
    }
    const snapshot = ring.copyAll()
    const output: Extract<WorkerOutput, { type: 'history-snapshot' }> = {
      type: 'history-snapshot',
      requestId,
      names: this.historyChannels.map(channel => channel.name),
      boundaries: snapshot.boundaries.buffer as ArrayBuffer,
      itemCount: snapshot.times.length,
      channelCount: ring.channelCount,
      times: snapshot.times.buffer as ArrayBuffer,
      values: snapshot.values.buffer as ArrayBuffer,
    }
    this.post(output, [output.times, output.values, output.boundaries])
  }

  private acceptWaveformFrame(decoded: StreamFrame): void {
    const currentRing = this.ring as TypedRingBuffer
    if (decoded.flags !== 0 && decoded.flags !== WAVEFORM_SAMPLE_MAJOR_FLOAT32) {
      throw new RangeError('VOFA waveform payload must be sample-major Float32')
    }
    if (decoded.sequence <= 0n || (
      this.lastDataSequence !== null && decoded.sequence <= this.lastDataSequence
    )) {
      throw new RangeError('VOFA sequence must increase strictly')
    }

    let channelCount = currentRing.channelCount
    if (decoded.itemCount > 0) {
      const sampleBytes = decoded.itemCount * Float32Array.BYTES_PER_ELEMENT
      if (decoded.payload.byteLength % sampleBytes !== 0) {
        throw new RangeError('VOFA payload is not aligned to complete Float32 samples')
      }
      channelCount = decoded.payload.byteLength / sampleBytes
      if (
        !Number.isSafeInteger(channelCount)
        || channelCount <= 0
        || channelCount > MAX_WAVEFORM_CHANNELS
      ) {
        throw new RangeError('VOFA payload channel count is outside the supported range')
      }
    } else if (decoded.payload.byteLength !== 0) {
      throw new RangeError('empty VOFA batches must not contain payload bytes')
    }
    const expectedBytes = decoded.itemCount * channelCount * Float32Array.BYTES_PER_ELEMENT
    if (decoded.payload.byteLength !== expectedBytes) {
      throw new RangeError('VOFA payload length does not match its sample and channel counts')
    }
    const values = new Float32Array(decoded.payload)
    for (let index = 0; index < values.length; index += 1) {
      if (!Number.isFinite(values[index])) {
        throw new RangeError('VOFA payload values must all be finite')
      }
    }
    const batchMilliseconds = Number(decoded.timestampNs) / 1_000_000
    if (!Number.isFinite(batchMilliseconds)) {
      throw new RangeError('VOFA batch timestamp is outside the numeric range')
    }
    const timing = this.buildMonotonicTimes(batchMilliseconds, decoded.itemCount)
    const nextRing = channelCount === currentRing.channelCount
      ? currentRing
      : new TypedRingBuffer(currentRing.capacity, channelCount)

    // Commit only after the entire frame, its dynamic configuration, values,
    // sequence, and timestamps have validated successfully.
    nextRing.appendBatch(timing.times, values)
    const channelChanged = nextRing !== currentRing
    if (channelChanged) {
      this.ring = nextRing
      this.frozenRing = null
      this.post({ type: 'channels', channelCount })
    }
    if (this.lastDataSequence !== null && decoded.sequence > this.lastDataSequence + 1n) {
      this.transportDroppedBatches += Number(decoded.sequence - this.lastDataSequence - 1n)
    }
    this.lastDataSequence = decoded.sequence
    this.lastNumericTimestampMs = timing.lastTimestamp
    this.lastNumericSpacingMs = timing.spacing
    const output: Extract<WorkerOutput, { type: 'waveform-batch' }> = {
      type: 'waveform-batch',
      sequence: decoded.sequence,
      timestampNs: decoded.timestampNs,
      itemCount: decoded.itemCount,
      channelCount,
      layout: 'sample-major-float32',
      bufferStartMs: nextRing.length ? nextRing.timeAt(0) : null,
      bufferEndMs: nextRing.length ? nextRing.timeAt(nextRing.length - 1) : null,
      values: decoded.payload,
      times: timing.times.buffer as ArrayBuffer,
    }
    this.post(output, [output.values, output.times])
  }

  private buildMonotonicTimes(
    batchMilliseconds: number,
    itemCount: number,
  ): { times: Float64Array; lastTimestamp: number | null; spacing: number | null } {
    const times = new Float64Array(itemCount)
    if (itemCount === 0) {
      return {
        times,
        lastTimestamp: this.lastNumericTimestampMs,
        spacing: this.lastNumericSpacingMs,
      }
    }
    const previous = this.lastNumericTimestampMs
    const ulpStep = Math.max(
      0.000001,
      Math.abs(previous ?? batchMilliseconds) * Number.EPSILON * 4,
    )
    let spacing = ulpStep
    let first = batchMilliseconds - spacing * (itemCount - 1)
    if (previous !== null) {
      const observed = (batchMilliseconds - previous) / itemCount
      if (observed > 0) {
        const pauseSafeMaximum = this.lastNumericSpacingMs === null
          ? observed
          : Math.max(ulpStep, this.lastNumericSpacingMs * 4)
        spacing = Math.max(ulpStep, Math.min(observed, pauseSafeMaximum))
        first = batchMilliseconds - spacing * (itemCount - 1)
        if (first <= previous) first = previous + spacing
      } else {
        spacing = Math.max(ulpStep, this.lastNumericSpacingMs ?? ulpStep)
        first = previous + spacing
      }
    }
    for (let index = 0; index < itemCount; index += 1) {
      const candidate = first + spacing * index
      times[index] = index === 0 || candidate > times[index - 1]
        ? candidate
        : times[index - 1] + ulpStep
    }
    return { times, lastTimestamp: times[itemCount - 1], spacing }
  }

  private noteDataSequence(sequence: bigint): void {
    if (this.lastDataSequence !== null && sequence > this.lastDataSequence + 1n) {
      this.transportDroppedBatches += Number(sequence - this.lastDataSequence - 1n)
    }
    this.lastDataSequence = sequence
  }

  private appendSystemViewFrame(sequence: bigint, itemCount: number, payload: ArrayBuffer): void {
    if (payload.byteLength !== itemCount * SYSTEMVIEW_RECORD_SIZE) {
      throw new RangeError('SystemView payload must contain fixed 48-byte records')
    }
    const view = new DataView(payload)
    const decodedEvents: Array<{ event: SystemViewEvent; ticks: bigint }> = []
    for (let offset = 0; offset < payload.byteLength; offset += SYSTEMVIEW_RECORD_SIZE) {
      const kindId = view.getUint8(offset)
      const kind = SYSTEMVIEW_KIND_NAMES[kindId]
      const flags = view.getUint8(offset + 1)
      if (!kind || (flags & ~(SYSTEMVIEW_HAS_TICKS | SYSTEMVIEW_HAS_TIME_US | SYSTEMVIEW_HAS_DELTA_US)) !== 0
        || view.getUint16(offset + 2, true) !== 0) {
        throw new RangeError('malformed SystemView record')
      }
      const contextId = view.getUint32(offset + 4, true)
      const ticks = view.getBigUint64(offset + 8, true)
      const timeUs = view.getFloat64(offset + 16, true)
      const deltaUs = view.getFloat64(offset + 24, true)
      const aux0 = view.getFloat64(offset + 32, true)
      const aux1 = view.getFloat64(offset + 40, true)
      if (![timeUs, deltaUs, aux0, aux1].every(Number.isFinite)) {
        throw new RangeError('SystemView numeric fields must be finite')
      }
      const event: SystemViewEvent = { kind }
      if (flags & SYSTEMVIEW_HAS_TICKS) {
        event.t_ticks = ticks
        event.t_ticks_exact = ticks.toString()
      }
      if (flags & SYSTEMVIEW_HAS_TIME_US) event.t_us = timeUs
      if (flags & SYSTEMVIEW_HAS_DELTA_US) event.cpu_delta_us = deltaUs
      if ([4, 5, 6, 7, 8, 9, 21, 29].includes(kindId)) event.task_id = contextId
      if (kindId === 2) event.isr_id = contextId
      if (kindId === 9) event.prio = Math.trunc(aux0)
      if (kindId === 7) event.cause = Math.trunc(aux0)
      if (kindId === 21) {
        event.stack_base = Math.trunc(aux0)
        event.stack_size = Math.trunc(aux1)
      }
      if (kindId === 23) {
        event.kind = `raw_${contextId}`
        event.event_id = contextId
      }
      decodedEvents.push({ event, ticks })
    }
    if (!this.systemViewEvents || !this.systemViewIntervals) {
      // Numeric/UART streams do not need trace storage. Allocate both rings
      // only after validating a trace frame, before publishing either one.
      const events = new SystemViewEventRing<SystemViewEvent>(this.configuredCapacity)
      const intervals = new SystemViewIntervalRing(this.configuredCapacity)
      this.systemViewEvents = events
      this.systemViewIntervals = intervals
    }
    const previousSequence = this.lastDataSequence
    this.noteDataSequence(sequence)
    if (previousSequence !== null && sequence > previousSequence + 1n) {
      this.abandonSystemViewContext()
    }
    this.systemViewMode = true
    if (decodedEvents.length && this.tickOrigin === null) {
      this.tickOrigin = decodedEvents[0].ticks
    }
    for (const decoded of decodedEvents) {
      this.ingestSystemViewEvent(decoded.event, decoded.ticks)
    }
  }

  private ingestSystemViewEvent(event: SystemViewEvent, ticks: bigint): void {
    if (ticks > this.latestSystemViewTick) this.latestSystemViewTick = ticks
    if (event.kind === 'task_info' && event.task_id !== undefined) {
      this.updateSystemViewContext(CONTEXT_TASK, event.task_id, { priority: event.prio })
    } else if (event.kind === 'stack_info' && event.task_id !== undefined) {
      this.updateSystemViewContext(CONTEXT_TASK, event.task_id, {
        stackBase: event.stack_base,
        stackSize: event.stack_size,
      })
    }

    if (event.kind === 'task_start_exec' && event.task_id !== undefined) {
      this.updateSystemViewContext(CONTEXT_TASK, event.task_id)
      this.suspendedContexts = []
      this.closeCurrentSystemViewInterval(ticks)
      this.openSystemViewContext(CONTEXT_TASK, event.task_id, ticks, event)
    } else if (
      (event.kind === 'task_stop_exec' || event.kind === 'task_stop_ready')
      && this.currentContext?.type === CONTEXT_TASK
      && event.task_id === this.currentContext.id
    ) {
      this.closeCurrentSystemViewInterval(ticks)
    } else if (event.kind === 'isr_enter') {
      if (this.currentContext) {
        this.suspendedContexts.push({
          type: this.currentContext.type,
          id: this.currentContext.id,
        })
        this.closeCurrentSystemViewInterval(ticks)
      }
      const isrId = event.isr_id ?? 0
      this.updateSystemViewContext(CONTEXT_ISR, isrId)
      this.openSystemViewContext(CONTEXT_ISR, isrId, ticks, event)
    } else if (event.kind === 'isr_exit') {
      if (this.currentContext?.type === CONTEXT_ISR) {
        event.isr_id = this.currentContext.id
        this.closeCurrentSystemViewInterval(ticks)
      }
      const resume = this.suspendedContexts.pop()
      if (resume) this.openSystemViewContext(resume.type, resume.id, ticks)
    } else if (event.kind === 'isr_to_scheduler') {
      if (this.currentContext?.type === CONTEXT_ISR) {
        event.isr_id = this.currentContext.id
        this.closeCurrentSystemViewInterval(ticks)
      }
      this.suspendedContexts = []
      this.updateSystemViewContext(CONTEXT_SCHEDULER, 0)
      this.openSystemViewContext(CONTEXT_SCHEDULER, 0, ticks, event)
    } else if (event.kind === 'overflow') {
      // An Overflow means records between the previous event and this marker
      // are missing. Do not turn the open context into a complete interval:
      // doing so renders a long, fabricated task run (HPM can lose seconds of
      // task-switch records while the probe reports one marker). The marker
      // remains in the event ring, and the next explicit context event starts
      // a new trustworthy interval.
      this.abandonSystemViewContext()
    } else if (event.kind === 'trace_stop') {
      this.closeCurrentSystemViewInterval(ticks)
      this.abandonSystemViewContext()
    } else if (event.kind === 'idle') {
      this.closeCurrentSystemViewInterval(ticks)
      this.suspendedContexts = []
      this.updateSystemViewContext(CONTEXT_IDLE, 0)
      this.openSystemViewContext(CONTEXT_IDLE, 0, ticks, event)
    }
    this.systemViewEvents?.append(event, ticks)
  }

  private contextKey(type: number, id: number): string {
    return `${type}:${id >>> 0}`
  }

  private updateSystemViewContext(
    type: number,
    id: number,
    patch: Partial<SystemViewContextMetadata> = {},
  ): void {
    const key = this.contextKey(type, id)
    const current = this.systemViewContextCatalog.get(key) || { type, id: id >>> 0 }
    if (!this.systemViewContextCatalog.has(key) || Object.keys(patch).length) {
      this.systemViewContextCatalog.set(key, { ...current, ...patch, type, id: id >>> 0 })
    }
  }

  private openSystemViewContext(
    type: number,
    id: number,
    tick: bigint,
    openingEvent?: SystemViewEvent,
  ): void {
    this.currentContext = { type, id: id >>> 0, tick, openingEvent }
  }

  private closeCurrentSystemViewInterval(endTick: bigint): void {
    const current = this.currentContext
    if (current && endTick > current.tick) {
      const ring = this.systemViewIntervals
      if (ring && ring.length === ring.capacity) {
        this.systemViewDurations.get(this.contextKey(ring.contextTypeAt(0), ring.taskIdAt(0)))!
          .remove(safeTickDifference(ring.endTickAt(0), ring.startTickAt(0)))
      }
      const duration = safeTickDifference(endTick, current.tick)
      const key = this.contextKey(current.type, current.id)
      let durations = this.systemViewDurations.get(key)
      if (!durations) { durations = new SystemViewDurations(); this.systemViewDurations.set(key, durations) }
      durations.add(duration)
      ring?.append(current.id, current.tick, endTick, current.type)
      if (current.openingEvent) {
        current.openingEvent.duration_ticks = duration
      }
    }
    this.currentContext = null
  }

  private abandonSystemViewContext(): void {
    this.currentContext = null
    this.suspendedContexts = []
  }

  private updateBackendDrops(payload: ArrayBuffer): void {
    const parsed = JSON.parse(new TextDecoder().decode(payload)) as BackendDrops
    const batches = nonNegativeInteger(parsed.dropped_batches)
    const items = nonNegativeInteger(parsed.dropped_items)
    const bytes = nonNegativeInteger(parsed.dropped_bytes)
    if (batches === null || items === null || bytes === null) {
      throw new TypeError('CONTROL drop counters must be non-negative integers')
    }
    // Hub counters are cumulative. max() avoids regressions from a stale
    // heartbeat while keeping backend loss independent of transport gaps.
    this.backendDroppedBatches = Math.max(this.backendDroppedBatches, batches)
    this.backendDroppedItems = Math.max(this.backendDroppedItems, items)
    this.backendDroppedBytes = Math.max(this.backendDroppedBytes, bytes)
  }

  private visibleRange(message: Extract<WorkerInput, { type: 'visible-range' }>): void {
    const ring = this.frozenRing ?? this.ring
    if (!ring) {
      this.post({ type: 'error', code: 'NOT_CONFIGURED', message: 'configure the worker before ranges' })
      return
    }
    if (
      !Number.isFinite(message.start)
      || !Number.isFinite(message.end)
      || message.end < message.start
      || !Number.isInteger(message.pixelWidth)
      || message.pixelWidth <= 0
      || (message.gapThresholdMs !== undefined && (!Number.isFinite(message.gapThresholdMs) || message.gapThresholdMs <= 0))
    ) {
      this.post({ type: 'error', code: 'INVALID_RANGE', message: 'visible range or pixel width is invalid' })
      return
    }
    if (this.systemViewMode) {
      this.systemViewVisibleRange(message)
      return
    }
    const selection = ring.selectMinMaxEnvelope(
      message.start, message.end, message.pixelWidth, message.formulas?.slice(0, ring.channelCount).map(signalFormula),
      (this.frozenRing ? this.frozenExactSampleTimes : this.exactSampleTimes) === true ? message.gapThresholdMs : undefined,
    )
    const selectedLogical = selection.logicalIndices.subarray(0, selection.pointCount)
    if (!this.timeIndexScratch || this.timeIndexScratch.length < ring.length) this.timeIndexScratch = new Int32Array(ring.length)
    const timeIndexByLogical = this.timeIndexScratch
    let firstLogical = ring.length
    let lastLogical = -1
    for (let point = 0; point < selectedLogical.length; point += 1) {
      const logical = selectedLogical[point]
      timeIndexByLogical[logical] = -1
      firstLogical = Math.min(firstLogical, logical)
      lastLogical = Math.max(lastLogical, logical)
    }
    let uniqueCount = 0
    for (let logical = firstLogical; logical <= lastLogical; logical += 1) {
      if (timeIndexByLogical[logical] === -1) {
        timeIndexByLogical[logical] = ++uniqueCount
      }
    }
    const times = new Float64Array(uniqueCount)
    for (let logical = firstLogical; logical <= lastLogical; logical += 1) {
      const oneBasedTimeIndex = timeIndexByLogical[logical]
      if (oneBasedTimeIndex > 0) {
        times[oneBasedTimeIndex - 1] = ring.timeAt(logical)
      }
    }
    const timeIndices = new Uint32Array(selection.pointCount)
    const values = new Float32Array(selection.pointCount)
    for (let channel = 0; channel < ring.channelCount; channel += 1) {
      const first = selection.channelOffsets[channel]
      const afterLast = selection.channelOffsets[channel + 1]
      for (let point = first; point < afterLast; point += 1) {
        const logical = selectedLogical[point]
        timeIndices[point] = timeIndexByLogical[logical] - 1
        values[point] = ring.valueAt(logical, channel)
      }
    }
    for (let point = 0; point < selectedLogical.length; point += 1) {
      timeIndexByLogical[selectedLogical[point]] = 0
    }
    const output: Extract<WorkerOutput, { type: 'render-envelope' }> = {
      type: 'render-envelope',
      mode: 'min-max-v1',
      timestampKind: 'sample-milliseconds',
      requestId: message.requestId,
      pixelWidth: message.pixelWidth,
      channelCount: ring.channelCount,
      pointCount: selection.pointCount,
      candidateSampleCount: selection.candidateSampleCount,
      ...(selection.timing ? { sampleTiming: {
        thresholdMs: selection.timing.thresholdMs,
        maxIntervalMs: selection.timing.maxIntervalMs,
        intervalCount: selection.timing.intervalCount,
        gapCount: selection.timing.gapCount,
        startMs: message.start, endMs: message.end,
        ...(selection.timing.emptyIntervals.length ? {emptyIntervals: Float64Array.from(selection.timing.emptyIntervals)} : {}),
        columns: selection.timing.columns.buffer as ArrayBuffer,
        segmentIds: selection.segmentIds!.slice().buffer as ArrayBuffer,
      } } : {}),
      ...(this.frozenRing && ring.length ? {
        frozenStartMs: ring.timeAt(0), frozenEndMs: ring.timeAt(ring.length - 1),
      } : {}),
      channelOffsets: selection.channelOffsets.buffer as ArrayBuffer,
      times: times.buffer,
      timeIndices: timeIndices.buffer,
      values: values.buffer,
    }
    this.post(output, [
      ...(output.sampleTiming?.emptyIntervals ? [output.sampleTiming.emptyIntervals.buffer as ArrayBuffer] : []),
      output.channelOffsets, output.times, output.timeIndices, output.values,
      ...(output.sampleTiming ? [output.sampleTiming.columns, output.sampleTiming.segmentIds] : []),
    ])
  }

  private systemViewVisibleRange(message: Extract<WorkerInput, { type: 'visible-range' }>): void {
    const origin = this.tickOrigin ?? 0n
    const rangeStart = origin + BigInt(Math.floor(message.start))
    const rangeEnd = origin + BigInt(Math.floor(message.end))
    const intervalRing = this.systemViewIntervals as SystemViewIntervalRing
    const selection = intervalRing.selectEnvelope(rangeStart, rangeEnd, message.pixelWidth)
    const openContextVisible = this.currentContext !== null
      && this.latestSystemViewTick > this.currentContext.tick
      && this.currentContext.tick <= rangeEnd
      && this.latestSystemViewTick >= rangeStart
    const intervalCount = selection.count + (openContextVisible ? 1 : 0)
    const taskIds = new Uint32Array(intervalCount)
    const contextTypes = new Uint8Array(intervalCount)
    const starts = new Float64Array(intervalCount)
    const ends = new Float64Array(intervalCount)
    const startTicks = new BigUint64Array(intervalCount)
    const endTicks = new BigUint64Array(intervalCount)
    for (let outputIndex = 0; outputIndex < selection.count; outputIndex++) {
      const logical = selection.logicalIndices[outputIndex]
      const startTick = intervalRing.startTickAt(logical)
      const endTick = intervalRing.endTickAt(logical)
      taskIds[outputIndex] = intervalRing.taskIdAt(logical)
      contextTypes[outputIndex] = intervalRing.contextTypeAt(logical)
      starts[outputIndex] = safeTickDifference(startTick, origin)
      ends[outputIndex] = safeTickDifference(endTick, origin)
      startTicks[outputIndex] = startTick
      endTicks[outputIndex] = endTick
    }
    if (openContextVisible && this.currentContext) {
      const outputIndex = selection.count
      taskIds[outputIndex] = this.currentContext.id
      contextTypes[outputIndex] = this.currentContext.type
      starts[outputIndex] = safeTickDifference(this.currentContext.tick, origin)
      ends[outputIndex] = safeTickDifference(this.latestSystemViewTick, origin)
      startTicks[outputIndex] = this.currentContext.tick
      endTicks[outputIndex] = this.latestSystemViewTick
    }

    const eventRing = this.systemViewEvents as SystemViewEventRing<SystemViewEvent>
    const firstEvent = eventRing.lowerBound(rangeStart)
    const afterLastEvent = eventRing.upperBound(rangeEnd)
    const eventCount = afterLastEvent - firstEvent
    const outputFirst = Math.max(firstEvent, afterLastEvent - 120)
    const events: SystemViewEvent[] = []
    for (let logical = outputFirst; logical < afterLastEvent; logical++) {
      const tick = eventRing.tickAt(logical)
      events.push({
        ...eventRing.eventAt(logical),
        t_ticks: tick,
        t_ticks_exact: tick.toString(),
        t_relative: safeTickDifference(tick, origin),
      })
    }
    const output: Extract<WorkerOutput, { type: 'systemview-visible' }> = {
      type: 'systemview-visible',
      requestId: message.requestId,
      intervalCount,
      candidateIntervalCount: selection.candidateCount,
      eventCount,
      latestTime: safeTickDifference(this.latestSystemViewTick, origin),
      tickOrigin: origin,
      taskIds: taskIds.buffer,
      contextTypes: contextTypes.buffer,
      starts: starts.buffer,
      ends: ends.buffer,
      startTicks: startTicks.buffer,
      endTicks: endTicks.buffer,
      events,
      // Context statistics describe the retained trace, not just the pixels
      // currently visible in the timeline. Keeping this independent from the
      // viewport prevents Runtime counts from restarting as follow advances.
      contexts: this.systemViewContextSummaries(message.summaryIntervalMs),
    }
    this.post(output, [
      output.taskIds, output.contextTypes, output.starts, output.ends,
      output.startTicks, output.endTicks,
    ])
  }

  private systemViewContextSummaries(intervalMs = 0): SystemViewContextSummary[] {
    const now = performance.now()
    // Live tables refresh at 5 Hz. Do not sort the entire retained trace on
    // every canvas frame. Inspection/export requests keep exact fresh results.
    if (!this.systemViewSummaryCache || !(intervalMs > 0)
      || now - this.systemViewSummaryAt >= Math.min(intervalMs, 1000)) {
      this.systemViewSummaryCache = this.buildSystemViewContextSummaries()
      this.systemViewSummaryAt = now
    }
    return this.systemViewSummaryCache
  }

  private buildSystemViewContextSummaries(): SystemViewContextSummary[] {
    const open = this.currentContext
    const openKey = open ? this.contextKey(open.type, open.id) : null
    return [...this.systemViewContextCatalog.entries()].map(([key, metadata]) => {
      const durations = this.systemViewDurations.get(key) || new SystemViewDurations()
      const openDuration = open && key === openKey
        ? safeTickDifference(this.latestSystemViewTick, open.tick) : undefined
      return {
        id: metadata.id,
        type: metadata.type,
        priority: metadata.priority,
        stackBase: metadata.stackBase,
        stackSize: metadata.stackSize,
        ...durations.summary(openDuration),
      }
    })
  }

  private reset(): void {
    this.resetSession()
    this.activeConnectionGeneration = null
    this.post(this.telemetry())
  }

  private resetSession(): void {
    this.systemViewSummaryCache = null
    this.systemViewSummaryAt = Number.NEGATIVE_INFINITY
    this.frozenRing = null
    this.exactSampleTimes = null
    this.nextSampleOrdinal = null
    this.frozenExactSampleTimes = null
    this.ring?.reset()
    this.systemViewMode = false
    this.systemViewEvents = null
    this.systemViewIntervals = null
    this.currentContext = null
    this.suspendedContexts = []
    this.systemViewContextCatalog.clear()
    this.systemViewDurations.clear()
    this.tickOrigin = null
    this.latestSystemViewTick = 0n
    this.lastNumericTimestampMs = null
    this.lastNumericSpacingMs = null
    this.superwatchMetadataVersion = 0
    this.historyChannels = []
    this.superwatchMetadataSignature = null
    this.serialDecoder = new TextDecoder('utf-8')
    this.serialLineFramer = new SerialLineFramer()
    this.serialBufferedItems = 0
    this.clearTelemetry()
  }

  private clearTelemetry(): void {
    this.lastDataSequence = null
    this.transportDroppedBatches = 0
    this.backendDroppedBatches = 0
    this.backendDroppedItems = 0
    this.backendDroppedBytes = 0
    this.acceptedFrames = 0
  }

  private telemetry(
    acceptedConnectionGeneration: number | null = null,
    acceptedFrameTicket: number | null = null,
  ): StreamTelemetry {
    return {
      type: 'telemetry',
      acceptedFrames: this.acceptedFrames,
      acceptedConnectionGeneration,
      acceptedFrameTicket,
      bufferedSamples: this.decoderMode.startsWith('serial-')
        ? this.serialBufferedItems
        : this.systemViewMode
          ? (this.systemViewEvents?.length ?? 0)
          : (this.ring?.length ?? 0),
      transportDroppedBatches: this.transportDroppedBatches,
      backendDroppedBatches: this.backendDroppedBatches,
      backendDroppedItems: this.backendDroppedItems,
      backendDroppedBytes: this.backendDroppedBytes,
      lastSequence: this.lastDataSequence,
    }
  }

  private error(
    code: Extract<WorkerOutput, { type: 'error' }>['code'],
    error: unknown,
    connectionGeneration?: number,
    frameTicket?: number,
  ): void {
    this.post({
      type: 'error',
      code,
      message: error instanceof Error ? error.message : String(error),
      ...(connectionGeneration === undefined ? {} : { connectionGeneration }),
      ...(frameTicket === undefined ? {} : { frameTicket }),
    })
  }
}

export type DecoderPortCommand =
  | { type: 'open-decoder'; id: number; port: MessagePort }
  | { type: 'close-decoder'; id: number }

// Only the workbench shares threads. Private ports keep request IDs, frozen
// snapshots, channel metadata and transferable buffers scoped to one plot.
export function createDecoderRouter(post: PostOutput) {
  const ports = new Map<number, MessagePort>()
  let standalone: StreamDecoder | undefined
  return (message: WorkerInput | DecoderPortCommand) => {
    if (message.type === 'open-decoder') {
      const { port, id } = message
      const decoder = new StreamDecoder((output, transfer = []) => port.postMessage(output, transfer))
      port.onmessage = (event: MessageEvent<WorkerInput>) => {
        try {
          decoder.handle(event.data)
        } catch (error) {
          // A failed snapshot or allocation must not terminate sibling plots.
          port.onmessage = null
          port.postMessage({ type: 'decoder-failed', message: String(error) })
        }
      }
      ports.set(id, port)
    } else if (message.type === 'close-decoder') {
      const port = ports.get(message.id)
      if (!port) return
      port.onmessage = null
      port.close()
      ports.delete(message.id)
    } else {
      standalone ??= new StreamDecoder(post)
      standalone.handle(message)
    }
  }
}

const scope = globalThis as typeof globalThis & {
  postMessage?: (message: WorkerOutput, transfer?: Transferable[]) => void
  onmessage?: ((event: MessageEvent<WorkerInput | DecoderPortCommand>) => void) | null
}

if (typeof document === 'undefined' && typeof scope.postMessage === 'function') {
  const route = createDecoderRouter((message, transfer = []) => scope.postMessage?.(message, transfer))
  scope.onmessage = event => route(event.data)
}
