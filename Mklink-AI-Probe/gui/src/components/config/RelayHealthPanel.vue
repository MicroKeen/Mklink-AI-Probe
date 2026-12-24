<script setup lang="ts">
import { computed } from 'vue'
import { Activity } from '@lucide/vue'
import { tr } from '../../composables/useLanguage'
import type { RelayHealth } from './relay'

const props = defineProps<{ health: RelayHealth; compact?: boolean; ended?: boolean }>()
const last = computed(() => props.health.events[props.health.events.length - 1])
const reports = computed(() => [...(props.health.jobs ?? [])].reverse())
function jobLabel(action: string, state: string) {
  const kind = action === 'offline_deploy' ? tr('脱机部署', 'Deployment')
    : action.startsWith('erase') ? tr('擦除', 'Erase') : tr('烧录', 'Flash')
  const result = state === 'succeeded' ? tr('成功', 'succeeded')
    : state === 'failed' ? tr('失败', 'failed')
    : state === 'running' ? tr('执行中，请勿重复提交', 'in progress, do not resubmit')
    : state === 'checking' ? tr('正在核对', 'checking')
    : tr('结果待确认，请勿重复提交', 'unknown, do not resubmit')
  return kind + ' · ' + result
}
function label(reason: string) {
  switch (reason) {
    case 'restored': return tr('原会话已恢复', 'Session restored')
    case 'network': return tr('本端中继连接中断', 'Local relay connection dropped')
    case 'site_network': return tr('中继检测到现场连接中断', 'Gateway lost the site connection')
    case 'engineer_network': return tr('中继检测到工程端连接中断', 'Gateway lost the engineer connection')
    case 'send_timeout': return tr('本端发送超时', 'Local send timed out')
    case 'heartbeat': return tr('本端心跳超时', 'Local heartbeat timed out')
    case 'site_heartbeat': return tr('现场心跳中断', 'Site heartbeat interrupted')
    case 'engineer_heartbeat': return tr('工程端心跳中断', 'Engineer heartbeat interrupted')
    case 'site_send_timeout': case 'engineer_send_timeout': return tr('中继转发超时', 'Gateway forwarding timed out')
    case 'site_delivery': case 'engineer_delivery': return tr('数据确认超时', 'Delivery receipt timed out')
    case 'viewer_gone': return tr('协助窗口保活已过期', 'Viewer lease expired')
    case 'source_unavailable': return tr('现场下载器已断开或更换', 'Site probe changed or disconnected')
    case 'proxy_unavailable': return tr('本机代理连接失败', 'Local proxy unavailable')
    case 'dns_unavailable': return tr('中继域名解析失败', 'Relay DNS lookup failed')
    case 'dial_failed': return tr('无法连接中继', 'Gateway unreachable')
    case 'resume_expired': return tr('重连超时，需重新配对', 'Reconnect timed out. Pair again.')
    case 'resume_denied': return tr('原会话不可恢复', 'Session no longer available')
    case 'expired': return tr('会话已过期', 'Session expired')
    case 'server_closed': return tr('中继已关闭连接', 'Gateway closed connection')
    default: return tr('会话已中断', 'Session interrupted')
  }
}
</script>
<template>
  <div class="relay-health" :class="{ compact, paused: health.recovering || ended }" data-testid="relay-health">
    <div class="summary" role="status">
      <Activity :size="15" />
      <strong v-if="health.recovering">{{ tr('正在重连', 'Reconnecting') }} · {{ health.remaining_s }} s</strong>
      <strong v-else-if="ended">{{ tr('连接已结束', 'Connection ended') }}</strong>
      <template v-else>
        <span>{{ tr('中继往返', 'Relay RTT') }} {{ health.latency_ms == null ? '—' : health.latency_ms + ' ms' }}</span>
        <span v-if="health.heartbeat_age_s != null">{{ tr('心跳', 'Heartbeat') }} {{ health.heartbeat_age_s }} {{ tr('秒前', 's ago') }}</span>
      </template>
      <span v-if="health.path === 'system_proxy'">{{ tr('经本机代理', 'Via local proxy') }}</span>
      <span v-if="last">{{ label(last.reason) }}</span>
    </div>
    <p v-if="health.recovering && !compact">{{ tr('已暂停新操作。恢复后会核对原任务，不会重发烧录命令。', 'New requests paused. Pending jobs will be checked without resubmitting.') }}</p>
    <div v-if="reports.length && !health.recovering" role="status">
      {{ tr('断线前最近任务', 'Last job before interruption') }} · {{ jobLabel(reports[0]!.action, reports[0]!.state) }}
      <details v-if="reports.length > 1">
        <summary>{{ tr('更早的任务', 'Earlier jobs') }}</summary>
        <div v-for="(job, i) in reports.slice(1)" :key="i">{{ jobLabel(job.action, job.state) }}</div>
      </details>
    </div>
    <details v-if="health.events.length && !compact">
      <summary>{{ tr('连接记录', 'Connection history') }}</summary>
      <div v-for="(event, i) in health.events" :key="i" class="entry">
        <time>{{ new Date(event.at * 1000).toLocaleTimeString() }}</time>
        {{ label(event.reason) }} <span v-if="event.latency_ms != null">· {{ event.latency_ms }} ms</span>
      </div>
    </details>
  </div>
</template>
<style scoped>
.relay-health { padding: 10px 14px; border: 1px solid var(--border); border-radius: 8px; font-size: 13px; }
.summary { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; font-variant-numeric: tabular-nums; }
.summary svg { color: var(--success, #34b489); }
.paused .summary svg, .paused strong { color: var(--accent); }
details, .entry, p { margin: 6px 0 0; }
summary { cursor: pointer; }
time { margin-right: 10px; font-variant-numeric: tabular-nums; }
.compact { border: 0; padding: 0; }
</style>
