<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'
import type { RelaySample } from './relay'

const props = defineProps<{ sample: RelaySample | null; streams: string[] }>()
const rtt = computed(() => props.streams.includes('rtt') && props.sample?.rtt)
const watchData = computed(() => props.streams.includes('superwatch') && props.sample?.superwatch)
const terminal = ref<HTMLElement>()
const history = ref<{ values: (number | null)[]; gap: boolean }[]>([])
let latestTs = 0

watch(rtt, async () => {
  const el = terminal.value
  if (el && el.scrollHeight - el.scrollTop - el.clientHeight > 24) return
  await nextTick()
  if (terminal.value) terminal.value.scrollTop = terminal.value.scrollHeight
}, { immediate: true })

// A repeated state poll is not a new measurement. Do not interpolate nulls,
// skipped rows or data across capture stops and channel layout changes.
watch(() => props.sample?.ts, ts => {
  const data = watchData.value
  if (!data || data.running === false) {
    latestTs = 0
    history.value = []
    return
  }
  if (!ts || ts <= latestTs) return
  latestTs = ts
  if (!data.values.length && !data.dropped) return
  const previous = history.value.at(-1)
  if (previous && data.values.length && previous.values.length !== data.values.length) history.value = []
  history.value.push({ values: data.values.slice(0, 16), gap: data.dropped > 0 })
  if (history.value.length > 90) history.value.shift()
}, { immediate: true })

const channels = computed(() => history.value.at(-1)?.values.map((value, index) => {
  const values = history.value.map(frame => frame.values[index])
  const numbers = values.filter((item): item is number => typeof item === 'number' && Number.isFinite(item))
  const scale = Math.max(...numbers.map(Math.abs)) || 1
  const min = Math.min(...numbers) / scale
  const span = Math.max(...numbers) / scale - min
  const dots: { x: number; y: number }[] = []
  const step = 212 / Math.max(1, values.length - 1)
  const path = values.map((v, i) => {
    if (v == null || !Number.isFinite(v)) return ''
    const x = values.length === 1 ? 110 : 4 + i * step
    const y = span ? 27 - 24 * ((v / scale - min) / span) : 15
    const fromLeft = Number.isFinite(values[i - 1]) && !history.value[i]?.gap
    const toRight = Number.isFinite(values[i + 1]) && !history.value[i + 1]?.gap
    if (!fromLeft && !toRight) {
      dots.push({ x, y })
      return ''
    }
    return (fromLeft ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1)
  }).join(' ')
  return { path, dots, radius: Math.min(2.2, step * 0.4), value: value != null && Number.isFinite(value) ? String(value) : '—' }
}) ?? [])
</script>

<template>
  <div v-if="sample" class="preview" data-testid="relay-preview">
    <div class="status">
      <strong :class="{ connected: sample.status.connected }">
        {{ sample.status.connected ? tr('现场探针已连接', 'Site probe connected') : tr('现场探针已断开', 'Site probe disconnected') }}
      </strong>
      <span>{{ sample.status.model }} · {{ sample.status.mcu || tr('未知芯片', 'Unknown MCU') }}</span>
      <span>{{ tr('最近采样', 'Latest sample') }} {{ new Date(sample.ts).toLocaleTimeString() }}</span>
    </div>
    <section v-if="rtt">
      <h4>RTT <small v-if="rtt.dropped">{{ tr('已跳过', 'Skipped') }} {{ rtt.dropped }} B</small></h4>
      <p v-if="rtt.running === false">{{ tr('现场 RTT 采集未开启。', 'RTT capture is off at the site.') }}</p>
      <pre v-else ref="terminal" tabindex="0" data-testid="relay-rtt-tail">{{ rtt.text || tr('等待新日志…', 'Waiting for new logs…') }}</pre>
    </section>
    <section v-if="watchData">
      <h4>SuperWatch <small v-if="watchData.dropped">{{ tr('已跳过样本', 'Skipped samples') }} {{ watchData.dropped }}</small></h4>
      <p v-if="watchData.running === false">{{ tr('现场 SuperWatch 采集未开启。', 'SuperWatch capture is off at the site.') }}</p>
      <template v-else-if="channels.length">
        <p>{{ tr('各通道按自身量程显示最近 90 个预览点，缺失处断开。', 'Each channel uses its own scale for up to 90 preview points. Gaps indicate missing samples.') }}</p>
        <div class="charts">
          <div v-for="(channel, index) in channels" :key="index" class="chart" data-testid="relay-channel">
            <span>CH{{ index + 1 }}</span>
            <strong>{{ channel.value }}</strong>
            <svg viewBox="0 0 220 30" preserveAspectRatio="none" aria-hidden="true">
              <path :d="channel.path" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" vector-effect="non-scaling-stroke" />
              <circle v-for="dot in channel.dots" :key="dot.x" :cx="dot.x" :cy="dot.y" :r="channel.radius" fill="currentColor" />
            </svg>
          </div>
        </div>
      </template>
      <p v-else>{{ tr('等待新样本…', 'Waiting for new samples…') }}</p>
    </section>
  </div>
  <p v-else>{{ tr('等待现场数据…', 'Waiting for site data…') }}</p>
</template>

<style scoped>
.preview { display: grid; gap: 14px; min-width: 0; grid-template-columns: minmax(0, 1fr); }
.status, h4 { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
.status, p { font-size: 13px; color: var(--muted); }
.status strong, small { color: var(--danger); }
.status .connected { color: var(--success); }
h4, p { margin: 0 0 6px; }
pre, .chart { font: 13px/1.5 var(--font-mono); border-radius: var(--radius); border: 1px solid var(--border); background: var(--bg); }
pre { height: 160px; padding: 10px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; margin: 0; }
.charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 300px), 1fr)); gap: 8px; }
.chart { display: grid; align-items: center; gap: 10px; padding: 6px 10px; grid-template-columns: auto 32% 1fr; }
.chart span { color: var(--muted); }
svg { width: 100%; height: 36px; color: var(--accent); }
</style>
