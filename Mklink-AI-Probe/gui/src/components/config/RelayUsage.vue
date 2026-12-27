<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChartNoAxesColumn, ChevronDown } from '@lucide/vue'
import { tr } from '../../composables/useLanguage'
import { relayError, relayRequest, type RelayState, type Usage } from './relay'

const props = defineProps<{ active: boolean; sessionId?: string; transport?: RelayState['transport'] }>()
const usage = ref<Usage>()
const current = computed(() => usage.value?.sessions.find(item => item.id === props.sessionId))
const loading = ref(false)
const error = ref('')
const counters = ['sent', 'received', 'attributed'] as const
const periods = ['today', 'month'] as const
const beijing = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
let request: AbortController | undefined
let timer: number | undefined

function bytes(count: number): string {
  if (count < 1024) return count + ' B'
  const unit = Math.min(4, Math.floor(Math.log2(count) / 10))
  return (count / 1024 ** unit).toFixed(2) + ' ' + ['B', 'KiB', 'MiB', 'GiB', 'TiB'][unit]
}

function date(seconds: number): string {
  const time = new Date(seconds * 1000)
  return Number.isFinite(time.getTime()) ? beijing.format(time) : '—'
}

async function refresh() {
  window.clearTimeout(timer)
  request?.abort()
  const current = new AbortController()
  request = current
  const timeout = window.setTimeout(() => current.abort(), 15000)
  loading.value = true
  error.value = ''
  try {
    const next = await relayRequest<Usage>('usage', current.signal)
    if (request === current) usage.value = next
  } catch (cause) {
    if (request === current) error.value = cause instanceof Error ? cause.message : 'unavailable'
  } finally {
    window.clearTimeout(timeout)
    if (request === current) {
      request = undefined
      loading.value = false
      if (props.active) timer = window.setTimeout(refresh, 30000)
    }
  }
}

onMounted(refresh)
watch(() => [props.active, props.active ? props.sessionId : ''] as const, refresh)
onBeforeUnmount(() => {
  window.clearTimeout(timer)
  request?.abort()
  request = undefined
})
</script>

<template>
  <details class="usage" data-testid="relay-usage">
    <summary>
      <ChartNoAxesColumn :size="17" aria-hidden="true" />
      <strong>{{ tr('我的中继流量', 'My relay usage') }}</strong>
      <span v-if="usage && !error">{{ tr('本月', 'This month') }} {{ bytes(usage.month.attributed) }}</span>
      <span>{{ tr('当前免费', 'Free of charge') }}</span>
      <ChevronDown :size="16" aria-hidden="true" />
    </summary>
    <div class="content">
      <header>
        <button class="btn" data-testid="relay-refresh" :disabled="loading" @click="refresh">{{ loading ? tr('读取中…', 'Loading…') : tr('刷新', 'Refresh') }}</button>
      </header>
      <p>{{ tr('按北京时间统计。局域网直连不计入中继流量，双向中继用量只归属工程师账号。', 'Totals use Beijing time. Direct LAN traffic is excluded. Relay traffic in both directions counts toward the engineer’s account only.') }}</p>
      <p v-if="active">
        <strong v-if="current && !error" data-testid="relay-current-usage">{{ tr('本场中继用量', 'Relay usage this session') }} {{ bytes(current.sent + current.received) }} · </strong>
        <strong v-else-if="transport === 'lan'">{{ tr('本场局域网直连', 'Direct LAN session') }} · </strong>
        {{ tr('协助期间每 30 秒自动刷新。', 'Usage refreshes every 30 seconds during a session.') }}
      </p>
      <p v-if="error" role="alert">{{ relayError(error) }}</p>
      <template v-else-if="usage">
        <div class="scroll">
          <table>
            <thead><tr>
              <th>{{ tr('周期', 'Period') }}</th>
              <th>{{ tr('发送', 'Sent') }}</th>
              <th>{{ tr('接收', 'Received') }}</th>
              <th>{{ tr('归属本账号', 'Attributed to me') }}</th>
            </tr></thead>
            <tbody>
              <tr v-for="period in periods" :key="period" :data-testid="'relay-' + period">
                <th scope="row">{{ period === 'today' ? tr('今日', 'Today') : tr('本月', 'This month') }}</th>
                <td v-for="key in counters" :key="key" :title="usage[period][key] + ' B'">{{ bytes(usage[period][key]) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <details v-if="usage.sessions.length">
          <summary>{{ tr('最近会话', 'Recent sessions') }} ({{ usage.sessions.length }})</summary>
          <div class="scroll">
            <table>
              <thead><tr>
                <th>{{ tr('开始 / 结束', 'Start / end') }}</th>
                <th>{{ tr('角色', 'Role') }}</th>
                <th>{{ tr('发送', 'Sent') }}</th>
                <th>{{ tr('接收', 'Received') }}</th>
                <th>{{ tr('归属本账号', 'Attributed to me') }}</th>
              </tr></thead>
              <tbody>
                <tr v-for="session in usage.sessions" :key="session.id" :title="session.id">
                  <td>{{ date(session.started_at) }}<br />{{ session.ended_at === null ? tr('进行中', 'Ongoing') : date(session.ended_at) }}</td>
                  <td>{{ session.role === 'engineer' ? tr('工程师', 'Engineer') : tr('现场', 'Site') }}<br /><code>{{ session.id.slice(0, 8) }}</code></td>
                  <td v-for="key in counters" :key="key" :title="session[key] + ' B'">{{ bytes(session[key]) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
        <p v-else>{{ tr('暂无会话记录。', 'No sessions yet.') }}</p>
      </template>
    </div>
  </details>
</template>

<style scoped>
.usage { border-top: 1px solid var(--border); font-size: 13px; }
.usage > summary { list-style: none; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 18px 0; color: var(--muted); }
.usage > summary::-webkit-details-marker { display: none; }
.usage > summary:hover, .usage[open] > summary strong { color: var(--fg); }
.usage > summary svg:last-child { margin-left: auto; }
.usage[open] > summary svg:last-child { transform: rotate(180deg); }
.content { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
header { justify-self: end; }
p { margin: 0; color: var(--muted); }
[role=alert] { color: var(--danger); }
summary { color: var(--accent); cursor: pointer; }
code { color: var(--muted); font-size: 11px; }
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; white-space: nowrap; text-align: right; font-variant-numeric: tabular-nums; }
th, td { padding: 8px; border-bottom: 1px solid var(--border-subtle, var(--border)); }
th:first-child, td:first-child { text-align: left; }
thead { color: var(--muted); }
tbody td:last-child { font-weight: 600; }
</style>
