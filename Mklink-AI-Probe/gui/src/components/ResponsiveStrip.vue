<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronsLeft, Menu } from '@lucide/vue'
import { display, needsCollapse } from '../composables/useDisplayLayout'
import { tr } from '../composables/useLanguage'

const props = defineProps<{ region: 'navigation' | 'dashboard'; title: string }>()
const host = ref<HTMLElement>()
const track = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()
const small = ref(false)
const opened = ref(false)
const folded = computed(() => display[props.region] === 'auto' ? small.value : display[props.region] === 'closed')
let observer: ResizeObserver | undefined
function measure() {
  const box = host.value, row = track.value
  if (!box?.clientWidth || !row || opened.value || box.querySelector(':focus-visible') || row.querySelector('details[open],dialog[open]')) return
  reveal()
  const height = window.innerHeight * 100 / display.scale
  small.value = needsCollapse(box.clientWidth, row.scrollWidth + 32, small.value)
    || needsCollapse(height, 655, small.value)
}
function close(focus = false) {
  opened.value = false
  if (focus) trigger.value?.focus()
  void nextTick(measure)
}
function outside(e: Event) {
  if (opened.value && !host.value?.contains(e.target as Node)) close()
}
function toggle() {
  if (opened.value) { close(true); return }
  opened.value = true
  void nextTick(() => (track.value?.querySelector<HTMLElement>('button.active')
    ?? track.value?.querySelector<HTMLElement>('button:not(:disabled)'))?.focus())
}
function pin(value: 'open' | 'closed') {
  display[props.region] = value
  opened.value = false
  void nextTick(() => (value === 'closed' ? trigger.value : track.value?.querySelector<HTMLElement>('.active'))?.focus())
}
function escape(event: KeyboardEvent) {
  if (!opened.value || event.defaultPrevented) return
  event.preventDefault()
  event.stopPropagation()
  close(true)
}
function select(event: MouseEvent) {
  if (opened.value && (event.target as Element).closest('button,a')) close(true)
}
function afterBlur() { void nextTick(measure) }
function reveal() {
  if (folded.value) return
  const viewport = track.value?.parentElement
  const active = track.value?.querySelector<HTMLElement>('.active')
  if (!viewport || !active) return
  const bounds = viewport.getBoundingClientRect(), button = active.getBoundingClientRect()
  const zoom = display.scale / 100
  if (button.left < bounds.left) viewport.scrollLeft -= (bounds.left - button.left) / zoom
  if (button.right > bounds.right) viewport.scrollLeft += (button.right - bounds.right) / zoom
}
watch(() => props.title, reveal, { flush: 'post' })
watch(folded, () => close())
watch(() => display.scale, measure, { flush:'post' })
onMounted(() => {
  observer = new ResizeObserver(measure)
  observer.observe(host.value!)
  observer.observe(track.value!)
  window.addEventListener('resize', measure)
  document.addEventListener('pointerdown', outside)
  document.addEventListener('focusin', outside)
  measure()
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('resize', measure)
  document.removeEventListener('pointerdown', outside)
  document.removeEventListener('focusin', outside)
})
</script>

<template>
  <div ref="host" class="responsive-strip" :class="{ folded, opened }" :data-region="region" @focusout="afterBlur" @keydown.esc="escape">
    <button v-if="folded" ref="trigger" type="button" class="strip-trigger" :aria-expanded="opened" @click="toggle">
      <Menu :size="16" aria-hidden="true" />{{ title }}
    </button>
    <div class="strip-viewport" :inert="folded && !opened">
      <div ref="track" class="strip-track" @click="select"><slot /></div>
      <button v-if="opened" type="button" class="strip-trigger" @click="pin('open')">{{ tr('固定展开', 'Pin open') }}</button>
    </div>
    <button v-if="!folded" type="button" class="strip-pin" aria-expanded="true" :aria-label="tr('收起', 'Collapse') + ' · ' + title" :title="tr('收起', 'Collapse')" @click="pin('closed')"><ChevronsLeft :size="15" /></button>
  </div>
</template>

<style scoped>
.responsive-strip { display:flex; flex:1 1 0; min-width:0; align-items:center; position:relative; }
.strip-track { width:max-content; }
.strip-viewport { min-width:0; overflow:auto; scrollbar-width:thin; }
.strip-pin,.strip-trigger { display:inline-flex; align-items:center; justify-content:center; gap:6px; background:transparent; color:var(--muted); border:1px solid transparent; border-radius:6px; cursor:pointer; min-height:28px; padding:0 5px; font-size:13px; white-space:nowrap; }
.strip-pin { flex:none; }
.strip-trigger { color:var(--fg); border-color:var(--border); padding:5px 9px; font-weight:600; }
.strip-pin:hover,.strip-trigger:hover { border-color:var(--accent); color:var(--accent); }
.folded .strip-viewport { position:absolute; visibility:hidden; overflow:hidden; width:0; height:0; }
.opened .strip-viewport { visibility:visible; z-index:980; top:100%; left:0; width:max-content; height:auto; max-height:calc(var(--app-height,100dvh) * .62); overflow:auto; padding:6px; border-radius:8px; background:var(--surface); border:1px solid var(--border); box-shadow:0 6px 24px #0003; }
.opened .strip-track :deep(:is(.app-nav,.tabs-bar)) { display:grid; width:max-content; overflow:visible; }
.opened .strip-track :deep(:is(.nav-tab,.tab-btn,.external-link)) { display:flex; justify-content:flex-start; align-items:center; text-align:left; padding:6px 12px; min-height:32px; height:auto; }
.opened .strip-track :deep(.active) { background:var(--accent-bg); border-color:transparent; border-radius:5px; }
.opened .strip-track :deep(.store-menu-panel) { position:static; box-shadow:none; }
</style>
