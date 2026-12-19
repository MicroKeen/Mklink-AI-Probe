<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { PanelsTopLeft } from '@lucide/vue'
import { tr } from '../composables/useLanguage'
import { display, resetDisplay, scales, type Region } from '../composables/useDisplayLayout'
import { mountDetailsMenu } from '../lib/detailsMenu'

const props = defineProps<{ dashboard: boolean; tab?: unknown }>()
const menu = ref<HTMLDetailsElement>()
const body = ref<HTMLElement>()
let dispose: (() => void) | undefined
onMounted(() => { dispose = mountDetailsMenu(menu.value!, body.value!) })
onBeforeUnmount(() => dispose?.())
function resetRegions() {
  for (const [name] of regions.value) display[name] = 'auto'
}
const regions = computed(() => {
  const items: [Region, string][] = [['navigation', tr('主导航', 'Navigation')]]
  if (props.dashboard) items.push(['dashboard', tr('仪表盘标签', 'Dashboard tabs')])
  if (props.dashboard && props.tab === 'superwatch') items.push(['signals', tr('信号与外设', 'Signals & peripherals')])
  return items
})
</script>

<template>
  <details ref="menu" class="display-menu">
    <summary class="language-toggle" data-testid="display-menu"><PanelsTopLeft :size="15" aria-hidden="true" />{{ tr('布局', 'Layout') }}</summary>
    <div ref="body" class="display-options">
      <label>{{ tr('界面密度', 'Spacing') }}
        <select v-model="display.density" data-testid="display-density">
          <option value="normal">{{ tr('标准', 'Comfortable') }}</option>
          <option value="compact">{{ tr('紧凑', 'Compact') }}</option>
        </select>
      </label>
      <label>{{ tr('界面缩放', 'Scale') }}
        <select v-model.number="display.scale" data-testid="display-scale">
          <option v-for="scale in scales" :key="scale" :value="scale">{{ scale }}%</option>
        </select>
      </label>
      <hr>
      <label v-for="[name, title] in regions" :key="name">{{ title }}
        <select v-model="display[name]" :data-testid="'pin-' + name">
          <option value="auto">{{ tr('自动', 'Automatic') }}</option>
          <option value="open">{{ tr('固定展开', 'Pin open') }}</option>
          <option value="closed">{{ tr('固定收起', 'Pin closed') }}</option>
        </select>
      </label>
      <button type="button" class="btn btn-secondary" data-testid="reset-regions" @click="resetRegions">{{ tr('本页区域恢复自动', 'Use automatic visibility') }}</button>
      <button type="button" class="btn btn-secondary" data-testid="reset-display" @click="resetDisplay">{{ tr('恢复默认显示', 'Reset display') }}</button>
    </div>
  </details>
</template>

<style scoped>
.display-options { display:grid; gap:8px; border:1px solid var(--border); border-radius:10px; padding:14px; background:var(--surface); color:var(--fg); box-shadow:0 8px 30px #0003; z-index:1000; }
.display-options label { display:flex; justify-content:space-between; gap:20px; align-items:center; font-size:13px; }
.display-options select { min-width:116px; padding:5px 8px; border:1px solid var(--border); border-radius:5px; background:var(--input-bg); color:var(--fg); }
.display-options hr { border:none; border-top:1px solid var(--border); }
.display-options button { min-height:28px; }
@media (max-height:700px) {
  .display-options { padding:8px; gap:5px; }
  .display-options select { padding-block:3px; }
  .display-options button { height:auto; padding-block:4px; }
}
</style>
