<template>
  <button type="button" class="copy-error" @click.stop="copy">
    {{ state === 'copied' ? tr('已复制', 'Copied') : state === 'failed' ? tr('请选中复制', 'Select text') : tr('复制', 'Copy') }}
  </button>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { tr } from '../composables/useLanguage'
import { writeClipboard } from '../lib/writeClipboard'

const props = defineProps<{ message: string }>()
const state = ref<'ready' | 'copied' | 'failed'>('ready')
async function copy() {
  try { await writeClipboard(props.message); state.value = 'copied' }
  catch { state.value = 'failed' }
}
</script>

<style scoped>
.copy-error {
  flex-shrink: 0;
  color: inherit;
  background: transparent;
  border: 1px solid currentColor;
  border-radius: 4px;
  padding: 3px 6px;
  cursor: pointer;
}
</style>
