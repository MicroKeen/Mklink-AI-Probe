<script setup lang="ts">
defineProps<{ active: boolean; label: string; disabled?: boolean }>()
</script>

<template>
  <button type="button" class="favorite-star" :disabled="disabled" :aria-label="label" :title="label" :aria-pressed="active">{{ active ? '★' : '☆' }}</button>
</template>

<style scoped>
.favorite-star { display: grid; place-items: center; width: 24px; height: 26px; padding: 0; border: 0; background: transparent; color: var(--muted); cursor: pointer; font: 18px/1 sans-serif; }
.favorite-star[aria-pressed=true], .favorite-star:hover { color: var(--accent); }
.favorite-star:focus-visible { outline: 2px solid var(--accent); border-radius: 3px; }
.favorite-star:disabled { opacity: .5; cursor: default; }
</style>
