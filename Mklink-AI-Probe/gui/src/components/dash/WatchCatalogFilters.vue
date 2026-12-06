<script setup lang="ts">
import { tr } from '../../composables/useLanguage'
defineProps<{ peripheral?: boolean; count: number }>()
const selected = defineModel<boolean>('selected', { required: true })
const favorites = defineModel<boolean>('favorites', { required: true })
</script>

<template>
  <div class="catalog-filters">
    <label><input v-model="selected" type="checkbox" :data-testid="peripheral ? 'peripheral-selected-only' : 'selected-only'" />{{ tr('仅已选', 'Selected only') }}</label>
    <label><input v-model="favorites" type="checkbox" :data-testid="peripheral ? 'peripheral-favorites' : 'variable-favorites'" />{{ peripheral ? tr('常用外设', 'Favorite peripherals') : tr('常用变量', 'Favorite variables') }} <span>{{ count }}</span></label>
    <slot />
  </div>
</template>

<style scoped>
.catalog-filters { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; padding: 6px 0; color: var(--muted); font-size: 12px; }
label { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
input { margin: 0; accent-color: var(--accent); }
span { font-variant-numeric: tabular-nums; }
</style>
