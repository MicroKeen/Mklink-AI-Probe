<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { tr } from '../../composables/useLanguage'
import { mountAnchoredPopover } from '../../lib/detailsMenu'

const props = defineProps<{ compact: boolean; editing: boolean }>()
const trigger = ref<HTMLButtonElement>()
const actions = ref<HTMLElement>()
const collapsed = ref(props.compact)
const opened = ref(false)
let popup: ReturnType<typeof mountAnchoredPopover> | undefined

// Change only the presentation. Keep the select and focused actions mounted.
function measure() {
  if (opened.value || actions.value?.contains(document.activeElement) || trigger.value === document.activeElement) return
  collapsed.value = props.compact
}
function toggle() {
  if (opened.value) { popup?.close(); return }
  popup?.dispose()
  popup = mountAnchoredPopover(trigger.value!, actions.value!, () => {
    opened.value = false
    void nextTick(measure)
  })
  opened.value = true
  popup.show()
  void nextTick(() => actions.value?.querySelector<HTMLElement>('select,button:not(:disabled)')?.focus())
}
function chosen(e: MouseEvent) {
  if (!opened.value || !(e.target as Element).closest('button')) return
  popup?.close()
  trigger.value?.focus()
}
function focusOut(event: FocusEvent) {
  const target = event.relatedTarget
  if (target instanceof Node && (actions.value?.contains(target) || trigger.value === target)) return
  void nextTick(() => {
    if (opened.value && target) popup?.close()
    measure()
  })
}
watch(() => props.compact, measure)
watch(collapsed, value => {
  if (!value) {
    popup?.dispose()
    popup = undefined
    actions.value?.removeAttribute('popover')
    actions.value?.removeAttribute('style')
  }
})
onBeforeUnmount(() => popup?.dispose())
</script>

<template>
  <button v-show="collapsed" ref="trigger" type="button" class="btn btn-secondary" :aria-expanded="opened"
    data-testid="workbench-more" @click="toggle" @focusout="focusOut">
    {{ editing ? tr('添加与更多…', 'Add & more…') : tr('更多…', 'More…') }}
  </button>
  <div ref="actions" class="extra-actions" :class="{ collapsed, opened }" @click="chosen" @focusout="focusOut">
    <slot />
  </div>
</template>

<style scoped>
.extra-actions { display:contents; }
.collapsed { display:none; }
.collapsed.opened { display:grid; gap:6px; padding:10px; border:1px solid var(--border); border-radius:8px; background:var(--surface); color:var(--fg); box-shadow:0 8px 20px #0003; z-index:1000; }
</style>
