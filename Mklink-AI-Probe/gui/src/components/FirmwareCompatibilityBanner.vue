<template>
  <aside v-if="compatibility?.warnings.length" class="compatibility-banner" role="status" data-testid="firmware-compatibility">
    <details>
      <summary>{{ tr('当前下载器的功能限制', 'Feature limits of the connected probe') }} · {{ compatibility.version }}</summary>
      <ul>
        <li v-for="warning in compatibility.warnings" :key="warning.required">
          {{ tr(warning.feature_zh, warning.feature) }}
        </li>
      </ul>
    </details>
  </aside>
</template>

<script setup lang="ts">
import type { FirmwareCompatibility } from '../types/mklink'
import { tr } from '../composables/useLanguage'
defineProps<{ compatibility?: FirmwareCompatibility | null }>()
</script>

<style scoped>
.compatibility-banner { padding: 10px 20px; background: var(--info-bg); color: var(--info); border-bottom: 1px solid var(--border); font-size: 13px; }
summary { cursor: pointer; }
ul { margin: 10px 0; padding-left: 20px; }
</style>
