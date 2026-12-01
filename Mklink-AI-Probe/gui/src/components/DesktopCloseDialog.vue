<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'
import { tr } from '../composables/useLanguage'

type Choice = 'exit' | 'hide'
const dialog = ref<HTMLDialogElement | null>(null)
const remember = ref(false)
const error = ref('')
const busy = ref(false)
let disposed = false
let unlisten: UnlistenFn | undefined

async function choose(action: Choice | 'cancel') {
  if (busy.value) return
  busy.value = true
  try {
    await invoke('resolve_desktop_close', { action, remember: action !== 'cancel' && remember.value })
    dialog.value?.close()
  } catch (err) {
    error.value = String(err)
    if (dialog.value && !dialog.value.open) dialog.value.showModal()
  } finally {
    busy.value = false
  }
}

function requestClose() {
  if (disposed || busy.value || dialog.value?.open) return
  remember.value = false
  error.value = ''
  dialog.value?.showModal()
}

onMounted(async () => {
  try {
    unlisten = await listen('desktop-close-requested', requestClose)
    if (disposed) { unlisten(); return }
    if (await invoke<boolean>('desktop_close_pending')) await requestClose()
  } catch (err) {
    console.error('Cannot register desktop close handler', err)
  }
})
onUnmounted(() => { disposed = true; unlisten?.() })
</script>

<template>
  <dialog ref="dialog" class="desktop-close" aria-labelledby="desktop-close-title"
    @cancel.prevent="choose('cancel')">
    <h2 id="desktop-close-title">{{ tr('关闭 MKLink AI Probe', 'Close MKLink AI Probe') }}</h2>
    <p>{{ tr('退出软件，还是将窗口隐藏到托盘？', 'Exit the app or hide this window in the system tray?') }}</p>
    <label><input v-model="remember" type="checkbox" /> {{ tr('记住我的选择', 'Remember my choice') }}</label>
    <p v-if="error" role="alert">{{ error }}</p>
    <div class="close-actions">
      <button class="btn" autofocus :disabled="busy" data-testid="close-hide" @click="choose('hide')">{{ tr('隐藏到托盘', 'Hide to Tray') }}</button>
      <button class="btn" :disabled="busy" data-testid="close-exit" @click="choose('exit')">{{ tr('退出软件', 'Exit App') }}</button>
    </div>
  </dialog>
</template>

<style scoped>
.desktop-close { width: min(400px, 90vw); box-sizing: border-box; padding: 24px; color: var(--fg); background: var(--surface); border: 1px solid var(--border); border-radius: 10px; }
.desktop-close::backdrop { background: rgb(0 0 0 / 58%); }
.desktop-close h2 { margin: 0 0 12px; font-size: 18px; }
.desktop-close label { display: inline-flex; align-items: center; gap: 6px; }
.close-actions { display: flex; justify-content: flex-end; gap: 12px; margin-top: 22px; }
</style>
