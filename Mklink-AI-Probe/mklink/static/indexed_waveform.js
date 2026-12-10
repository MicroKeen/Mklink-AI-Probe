import { SampleCadence, TIME_GAP } from './sample_cadence.js';
import { openRecording } from './recording_file.js';
import { lowerBound } from './superwatch_replay_data.js';
import { signalFormula } from './signal_formula.js';

// Keep the visible pixel envelope, the original raw values, and segment IDs.
function envelope(width, start, span, formula) {
  const buckets = new Map(), direct = [];
  let count = 0;
  const convert = formula ? signalFormula(formula) : value => value;
  return {
    add(time, value, segment) {
      const y = convert(value);
      if (!Number.isFinite(y)) return;
      const point = [time, value, segment], x = Math.max(0, Math.min(width - 1, Math.floor((time - start) / span * width)));
      if (++count <= width * 2) direct.push(point);
      const b = buckets.get(x);
      if (!b) buckets.set(x, { lo: point, hi: point, min: y, max: y });
      else {
        if (b.min > y) { b.min = y; b.lo = point; }
        if (b.max < y || b.min === b.max) { b.max = y; b.hi = point; }
      }
    },
    finish() {
      const points = count <= width * 2 ? direct : [...buckets.values()].flatMap(b =>
        b.lo === b.hi ? [b.lo] : b.lo[0] <= b.hi[0] ? [b.lo, b.hi] : [b.hi, b.lo]);
      return { points: points.map(p => p.slice(0, 2)), segments: points.map(p => p[2]) };
    },
  };
}

function lastStarted(entries, time) {
  let lo = 0, hi = entries.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (entries[mid].track[1] <= time) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

function recordingLayout(blocks) {
  const header = blocks[0].layout;
  if (!Array.isArray(header?.groups) || !header.groups.length || header.groups.length > 128 ||
      !header.groups.every(group => typeof group?.name === 'string' && group.name.trim() && group.name.length <= 128)) return;
  const groups = header.groups.map(group => ({
    name: group.name, height: Number.isFinite(group.height) ? Math.min(1000, Math.max(100, group.height)) : 200,
  }));
  const validGroup = i => Number.isInteger(i) && i >= 0 && i < groups.length;
  const members = Object.create(null);
  for (const block of blocks) {
    for (const name of Object.keys(block.tracks)) {
      const member = block.groupMembers?.[name];
      if (Array.isArray(member) && validGroup(member[0])) {
        members[name] = [member[0], Number.isInteger(member[1]) ? member[1] : null];
      }
    }
  }
  return {groups, defaultGroup: validGroup(header.defaultGroup) ? header.defaultGroup : 0, members};
}

export async function indexedWaveform(file) {
  const recording = await openRecording(file, 'superwatch');
  const { blocks } = recording, origin = blocks[0].start, duration = blocks.at(-1).end - origin;
  const tracks = new Map(), cache = new Map();
  const ends = blocks.map(b => b.end);
  let rows = 0, values = 0;
  // Opening/scrolling the overview must not inflate all payloads. Indexed
  // start/end stamps cover block boundaries, including runs of one-row blocks.
  let previousPeriod = 0, indexCadence = new SampleCadence();
  for (const [index, block] of blocks.entries()) {
    const period = block.rows > 1 ? (block.end - block.start) / (block.rows - 1) : previousPeriod;
    block.period = previousPeriod || period;
    const timeGap = indexCadence.observe(block.start, period);
    if (block.rows > 1 && period > 0) {
      indexCadence = new SampleCadence(period);
      indexCadence.observe(block.end);
      previousPeriod = period;
    }
    rows += block.rows;
    block.entries = [];
    for (const [name, track] of Object.entries(block.tracks)) {
      if (!tracks.has(name)) tracks.set(name, { entries: [], gaps: [], count: 0 });
      const channel = tracks.get(name), previous = channel.entries.at(-1);
      let gap = previous ? block.gap : 0;
      if (previous && !gap) {
        if (previous.index + 1 < index) gap = 2;
        else if (timeGap) gap = TIME_GAP;
      }
      const entry = { name, index, block, track, segment: (previous?.segment || 0) + Number(!!gap) };
      if (gap) channel.gaps.push([previous.track[7], track[1], gap]);
      channel.entries.push(entry);
      block.entries.push(entry);
      channel.count += track[0]; values += track[0];
    }
  }
  async function raw(block) {
    if (cache.has(block)) return cache.get(block);
    // Allocate from the per-block counts. This avoids retaining the whole time
    // series or building the legacy CSV parser's per-channel plotting indexes.
    const channels = new Map(Object.entries(block.tracks).map(([name, track]) => [
      name, { times: new Float64Array(track[0]), values: new Float64Array(track[0]), count: 0 },
    ]));
    const text = await (await recording.payload(block)).text();
    const cadence = new SampleCadence(block.period), breaks = [];
    let rows = 0, previous = block.start;
    for (const line of text.split('\n')) {
      if (!line) continue;
      const row = JSON.parse(line);
      if (row.event === 'discontinuity') continue;
      if (!Number.isFinite(row._t) || row._t < previous || row._t > block.end)
        throw new Error('Sample timestamp does not match the block index');
      if (cadence.observe(row._t)) breaks.push([previous, row._t]);
      previous = row._t; rows++;
      for (const [name, value] of Object.entries(row)) {
        if (name === '_t') continue;
        const channel = channels.get(name);
        if (!channel || channel.count >= channel.times.length || !Number.isFinite(value))
          throw new Error('Sample does not match the channel index');
        channel.times[channel.count] = row._t - block.start;
        channel.values[channel.count++] = value;
      }
    }
    if (block.rows !== rows || [...channels.values()].some(c => c.count !== c.times.length))
      throw new Error('Sample count does not match the block index');
    if (cache.size >= 4) cache.delete(cache.keys().next().value);
    const data = { origin: block.start, channels, breaks };
    cache.set(block, data);
    return data;
  }
  async function range(start, end, position, width, names, playing, formulas = {}, overview = false) {
    width = Math.min(2048, Math.max(1, Math.floor(width)));
    const span = Math.max(end - start, 1e-12), right = (playing ? Math.min(position, end) : end) + origin;
    const left = start + origin, at = position + origin;
    const selected = new Map();
    for (const name of names) {
      if (!tracks.has(name)) continue;
      const formula = Object.hasOwn(formulas, name) ? formulas[name] : '';
      selected.set(name, { formula, bins: envelope(width, start, span, formula), breaks: [], interiorCount: 0 });
    }
    // Read each intersecting block at most once for all selected signals.
    for (let i = lowerBound(ends, left); i < blocks.length && blocks[i].start <= right; i++) {
      const block = blocks[i];
      let data;
      for (const { name, track: t, segment } of block.entries) {
        const out = selected.get(name);
        if (!out || t[1] > right || t[7] < left) continue;
        const samePixel = Math.floor((t[1]-left)/span*width) === Math.floor((t[7]-left)/span*width);
        if (overview || (!out.formula && t[1] >= left && t[7] <= right && samePixel)) {
          let last = null;
          for (const j of [1, 3, 5, 7].sort((a,b) => t[a]-t[b])) {
            if (t[j] !== last && t[j] >= left && t[j] <= right) out.bins.add(t[j]-origin, t[j+1], segment + out.interiorCount);
            last = t[j];
          }
        } else {
          data ??= await raw(block);
          const c = data.channels.get(name);
          if (!c) throw new Error('Channel missing from indexed block');
          const from = lowerBound(c.times, left - data.origin), to = lowerBound(c.times, right - data.origin, true);
          let boundary = 0;
          for (let j = from; j < to; j++) {
            while (boundary < data.breaks.length && c.times[j] >= data.breaks[boundary][1] - data.origin) boundary++;
            out.bins.add(c.times[j] + (data.origin-origin), c.values[j], segment + out.interiorCount + boundary);
          }
          out.interiorCount += data.breaks.length;
          for (const b of data.breaks) if (b[1] > left && b[0] < right) out.breaks.push(b);
        }
      }
    }
    const channels = [];
    for (const [name, out] of selected) {
      const { entries, gaps } = tracks.get(name);
      const columns = new Uint8Array(width);
      for (const [before, after, reason] of gaps) {
        if (before >= right) break;
        if (after <= left) continue;
        out.breaks.push([before, after]);
        if (!(reason & 1)) continue;
        const x = Math.max(0, Math.floor((before-left)/span*width));
        columns.fill(1, x, Math.min(width, Math.max(x+1, Math.ceil((after-left)/span*width))));
      }
      let latest = null;
      const current = entries[lastStarted(entries, at)];
      if (current) {
        if (current.track[7] <= at) latest = current.track[8];
        else if (!overview) {
          const data = await raw(current.block), c = data.channels.get(name);
          const i = lowerBound(c.times, at-data.origin, true)-1;
          if (i >= 0) latest = c.values[i];
        }
      }
      const emptyIntervals = out.breaks.sort((a,b) => a[0]-b[0]).flatMap(b => [b[0]-origin, b[1]-origin]);
      channels.push({ name, ...out.bins.finish(), columns, emptyIntervals, latest });
    }
    return { start, end, position, width, channels };
  }
  const channels = [...tracks].map(([name, c]) => ({ name, count: c.count }));
  const overview = await range(0, duration, duration, 512, [...tracks.keys()], false, {}, true);
  return { range, metadata: { duration, origin, rows, values, format: 'mklog', incomplete: !recording.complete,
    layout: recordingLayout(blocks), channels, overview: overview.channels } };
}
