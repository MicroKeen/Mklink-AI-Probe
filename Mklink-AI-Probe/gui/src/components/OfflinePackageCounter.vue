<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useOfflineFlashApi } from '../composables/useOfflineFlashApi'
import { tr } from '../composables/useLanguage'
import { selectDownloadProbe } from '../lib/downloadProbe'
import type { PackageCounter } from '../types/offlineFlash'

const props = defineProps<{ probeId: string; preferred?: string }>()
const api = useOfflineFlashApi()
const paths = ref<string[]>([])
const selected = ref('')
const reading = ref(false)
const result = ref<PackageCounter>()
const error = ref('')
const searched = ref(false)
const status = computed(() => {
  switch (result.value?.state) {
    case 0: return result.value.maximum && result.value.used >= result.value.maximum ? tr('已达上限', 'Limit reached') : ''
    case 1: return tr('此包未启用计数。', 'Tracking is off for this package.')
    case 2: return tr('计数文件缺失，烧录已停用。', 'Counter file missing. Programming is blocked.')
    case 3: return tr('计数文件损坏或不匹配，烧录已停用。', 'Counter file invalid or mismatched. Programming is blocked.')
    case 4: return tr('上次烧录未完成，自动运行已停止。', 'Last run incomplete. Automatic runs are blocked.')
    case 5: return tr('包不存在或下载器读取失败。', 'Package missing or the probe could not read it.')
    default: return ''
  }
})
let generation = 0
async function refresh(list: boolean) {
  const current = ++generation
  const probeId = props.probeId
  reading.value = true
  result.value = undefined
  error.value = ''
  try {
    const headers = await selectDownloadProbe(probeId)
    if (current !== generation) return
    if (list) {
      const inventory = await api.counterPackages(probeId, headers)
      if (current !== generation || inventory.probe_id !== probeId) return
      paths.value = inventory.paths.filter(path => path.toLowerCase().endsWith('.mkp'))
      searched.value = true
      const preferred = props.preferred && '/' + props.preferred.replace(/^\/+/, '')
      if (!paths.value.includes(selected.value)) {
        selected.value = preferred && paths.value.includes(preferred) ? preferred : paths.value[0] || ''
      }
    }
    if (selected.value) {
      const path = selected.value
      const reply = await api.readCounter(probeId, path, headers)
      if (current === generation && reply.path === path && reply.probe_id === probeId) result.value = reply
    }
  } catch (problem) {
    if (current === generation) error.value = problem instanceof Error ? problem.message : String(problem)
  } finally {
    if (current === generation) reading.value = false
  }
}
watch(() => props.probeId, () => {
  generation++
  paths.value = []
  selected.value = ''
  searched.value = false
  reading.value = false
  result.value = undefined
  error.value = ''
})
</script>

<template>
  <section class="package-counter">
    <div class="counter-heading"><strong>{{ tr('下载器上的烧录次数', 'On-device package counts') }}</strong>
      <button class="btn btn-sm" type="button" :disabled="reading" data-testid="offline-counter-refresh" @click="refresh(true)">{{ tr('刷新', 'Refresh') }}</button>
    </div>
    <select v-if="paths.length" v-model="selected" class="form-select" :disabled="reading"
      :aria-label="tr('已部署的烧录包', 'Deployed package')" data-testid="offline-counter-package" @change="refresh(false)">
      <option v-for="path in paths" :key="path" :value="path">{{ path }}</option>
    </select>
    <p v-else-if="searched && !error">{{ tr('此下载器上没有可查看计数的任务。', 'No packages with available counters found on this probe.') }}</p>
    <div v-if="result && (result.state === 0 || result.state === 4)" class="counter-reading" data-testid="offline-counter-reading">
      {{ tr('已成功', 'Successful') }} <b>{{ result.used }}</b> / {{ result.maximum || tr('不限', 'Unlimited') }}
    </div>
    <div v-if="result && (result.state === 2 || result.state === 3)">{{ tr('累计成功上限', 'Success limit') }} {{ result.maximum || tr('不限', 'Unlimited') }}</div>
    <p v-if="status" role="status">{{ status }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.package-counter {display: grid; gap: .55rem; padding: .75rem 0; border-block: 1px solid var(--border, #59677955);}
.counter-heading {display: flex; justify-content: space-between; align-items: center; gap: .75rem;}
.package-counter p {margin: 0;}
.counter-reading {font-variant-numeric: tabular-nums;}
</style>
