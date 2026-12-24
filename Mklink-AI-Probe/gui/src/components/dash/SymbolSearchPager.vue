<script setup lang="ts">
import { computed } from 'vue'
import type { useSymbolSearch } from '../../composables/useSymbolSearch'
import { tr } from '../../composables/useLanguage'

const props = defineProps<{ search: ReturnType<typeof useSymbolSearch> }>()
const page = computed(() => props.search.number.value)
</script>

<template>
  <nav v-if="page > 1 || search.hasNext.value || search.expired.value" class="symbol-pager"
    :aria-label="tr('搜索结果分页', 'Search result pages')" :aria-busy="search.busy.value">
    <button type="button" v-if="page > 1 || search.expired.value" :disabled="search.busy.value"
      @click="search.restart()">{{ search.expired.value ? tr('重新搜索', 'Retry') : tr('首页', 'First') }}</button>
    <button type="button" v-if="search.hasPrevious.value" :disabled="search.busy.value"
      @click="search.previous()">{{ tr('上一页', 'Previous') }}</button>
    <span aria-live="polite">{{ tr(`第 ${page} 页`, `Page ${page}`) }}</span>
    <button type="button" v-if="search.hasNext.value" :disabled="search.busy.value"
      data-testid="symbol-next" @click="search.next()">{{ tr('下一页', 'Next') }}</button>
  </nav>
</template>

<style scoped>
.symbol-pager { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: 8px; padding: 4px 8px; font-size: 12px; color: var(--muted); }
.symbol-pager button { border: 1px solid var(--border); border-radius: 5px; padding: 3px 6px; background: transparent; font: inherit; color: var(--accent); cursor: pointer; }
.symbol-pager button:disabled { opacity: .55; cursor: wait; }
</style>
