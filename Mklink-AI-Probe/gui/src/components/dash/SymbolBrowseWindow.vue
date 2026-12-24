<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from '@lucide/vue'
import { tr } from '../../composables/useLanguage'
import type { VisibleSymbolRow } from '../../lib/symbolTree'

const props = defineProps<{
  rows: readonly VisibleSymbolRow[]
  generation: number
  query: string
  selectedOnly?: boolean
  favoritesOnly?: boolean
}>()

// Bound the DOM only. The complete tree stays available to expansion, selection
// and automation. Search already has server-side cursor pages.
const size = 256
const index = ref(0)
const last = computed(() => props.query.trim() ? 0 : Math.max(0, Math.ceil(props.rows.length / size) - 1))
const offset = computed(() => index.value * size)
const visible = computed(() => last.value ? props.rows.slice(offset.value, offset.value + size) : props.rows)
watch(() => [props.generation, props.query, props.selectedOnly, props.favoritesOnly], () => { index.value = 0 })
watch(last, n => { index.value = Math.min(index.value, n) })
</script>

<template>
  <nav v-if="last" class="browse-pages" :aria-label="tr('变量目录分页', 'Symbol list pages')">
    <button type="button" :disabled="!index" :aria-label="tr('首页', 'First')" @click="index = 0"><ChevronsLeft :size="15" /></button>
    <button type="button" :disabled="!index" :aria-label="tr('上一页', 'Previous')" @click="index--"><ChevronLeft :size="15" /></button>
    <span aria-live="polite">{{ offset + 1 }}–{{ offset + visible.length }} / {{ rows.length }}</span>
    <button type="button" :disabled="index >= last" :aria-label="tr('下一页', 'Next')" @click="index++"><ChevronRight :size="15" /></button>
    <button type="button" :disabled="index >= last" :aria-label="tr('末页', 'Last')" @click="index = last"><ChevronsRight :size="15" /></button>
  </nav>
  <slot :visible="visible" :offset="offset" />
</template>

<style scoped>
.browse-pages { display: flex; flex: none; align-items: center; justify-content: center; flex-wrap: wrap; gap: 4px; padding: 4px; font-variant-numeric: tabular-nums; font-size: 12px; color: var(--muted); }
.browse-pages button { display: grid; place-items: center; padding: 4px; border: 1px solid var(--border); border-radius: 4px; background: transparent; color: var(--accent); cursor: pointer; }
.browse-pages button:disabled { color: var(--muted); opacity: .5; cursor: default; }
.browse-pages span { padding: 0 4px; white-space: nowrap; }
</style>
