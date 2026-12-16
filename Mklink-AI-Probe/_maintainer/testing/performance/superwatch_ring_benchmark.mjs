// H05. Run with a Node version that supports direct TypeScript imports.
// Arguments: source roots A and B, original Float64 LE timestamps, new JSON path.
// --balanced alternates A/B/A and B/A/B to expose order and JIT effects.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFileSync, writeFileSync } from 'node:fs'
import { endianness } from 'node:os'
import { resolve } from 'node:path'
import { performance } from 'node:perf_hooks'
import { pathToFileURL } from 'node:url'

const [original, candidate, input, output, mode] = process.argv.slice(2)
const balanced = mode === '--balanced'
if (!output) throw new Error('Expected: source-A source-B timestamps.f64 report.json')
assert.equal(endianness(), 'LE')
const digest = bytes => createHash('sha256').update(bytes).digest('hex')
const sourceDigest = path => digest(readFileSync(path, 'utf8').replaceAll('\r\n', '\n'))

async function implementation(root) {
  const source = resolve(root, 'gui/src/lib/stream/typedRingBuffer.ts')
  const cadence = resolve(root, 'mklink/static/sample_cadence.js')
  const { TypedRingBuffer } = await import(pathToFileURL(source))
  const { SampleCadence } = await import(pathToFileURL(cadence))
  return { TypedRingBuffer, SampleCadence, sha256: sourceDigest(source), cadence: sourceDigest(cadence) }
}

const a = await implementation(original)
const b = await implementation(candidate)
assert.equal(a.cadence, b.cadence, 'The cadence algorithm must be fixed during H05')
const count = 500_000
const batch = 256
const bytes = readFileSync(input)
assert.ok(bytes.length >= count * 8 && bytes.length % 8 === 0)
const times = new Float64Array(bytes.buffer, bytes.byteOffset, count)
const values = Float32Array.from({ length: count * 2 }, (_, i) => Math.sin(i % 8000))
const chunks = []
for (let i = 0; i < count; i += batch) {
  chunks.push([times.subarray(i, i + batch), values.subarray(i * 2, (i + batch) * 2)])
}

function measure({ TypedRingBuffer, SampleCadence }, check) {
  const ring = new TypedRingBuffer(count, 2)
  const cadence = new SampleCadence()
  const start = performance.now()
  for (const [t, v] of chunks) ring.appendBatch(t, v, undefined, cadence, 0.04)
  const written = performance.now()
  let selection
  for (let i = 0; i < 6; i++) {
    selection = ring.selectMinMaxEnvelope(times[0] - 1, times[count - 1] + 1, 1440, undefined, 0.08)
  }
  const end = performance.now()
  const row = { appendMs: written - start, envelopeMs: (end - written) / 6 }
  if (check) {
    assert.equal(ring.length, count)
    assert.equal(digest(ring.timestamps), digest(times))
    assert.equal(digest(ring.values), digest(values))
    row.check = {
      boundaries: digest(ring.boundaries),
      indices: digest(selection.logicalIndices),
      offsets: digest(selection.channelOffsets),
      segments: digest(selection.segmentIds),
      points: selection.pointCount,
    }
  }
  return row
}

const warmup = 8
const samples = 96
const report = {
  node: process.version, count, batch, warmup, samples, balanced,
  source: [a.sha256, b.sha256], cadence: a.cadence,
  timeHash: digest(times), valueHash: digest(values), runs: [],
}
for (let i = -warmup; i < samples; i++) {
  const check = i === 0 || i === samples - 1
  const order = balanced && i % 2 !== 0 ? [b, a, b] : [a, b, a]
  const triplet = order.map(implementation => measure(implementation, check))
  if (check) {
    assert.deepEqual(triplet[0].check, triplet[1].check)
    assert.deepEqual(triplet[0].check, triplet[2].check)
  }
  if (i >= 0) report.runs.push(triplet)
}
writeFileSync(output, JSON.stringify(report, null, 2) + '\n', { flag: 'wx' })
console.log('H05: %d triplets, input and selection hashes verified', samples)
