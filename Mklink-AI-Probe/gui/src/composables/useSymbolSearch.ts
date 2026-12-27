import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import type { Ref } from 'vue'
import type { useSymbolCatalog } from './useSymbolCatalog'

type Source = Pick<ReturnType<typeof useSymbolCatalog>, 'generation' | 'searchSymbols'>
type Page = Awaited<ReturnType<Source['searchSymbols']>>

// The two panels have independent queries. Retain a short history for Back;
// only the current page participates in tree construction and DOM rendering.
export function useSymbolSearch(query: Ref<string>, source: Source, error: (message: string) => void) {
  const pages = shallowRef<Page[]>([])
  const index = ref(0)
  const base = ref(1)
  const busy = ref(false)
  const expired = ref(false)
  let revision = 0
  let pending: Promise<void> = Promise.resolve()
  const current = computed(() => pages.value[index.value])
  const items = computed(() => current.value?.items ?? [])
  const number = computed(() => base.value + index.value)
  const hasNext = computed(() => !expired.value && !!current.value?.nextCursor)

  async function fetchPage(key: string, cursor?: string) {
    const id = ++revision
    busy.value = true
    try {
      const page = cursor ? await source.searchSymbols(key, cursor) : await source.searchSymbols(key)
      if (revision !== id) return
      const updated = [...pages.value, page]
      if (updated.length > 8) {
        updated.shift()
        base.value++
      }
      pages.value = updated
      index.value = updated.length - 1
    } catch (cause) {
      if (revision !== id) return
      expired.value = true
      error(cause instanceof Error ? cause.message : String(cause))
    } finally {
      if (revision === id) busy.value = false
    }
  }
  function restart() {
    revision++
    busy.value = expired.value = false
    pages.value = []
    index.value = 0
    base.value = 1
    const key = query.value.trim()
    pending = key ? fetchPage(key) : Promise.resolve()
    return pending
  }
  function previous() {
    if (!busy.value && index.value > 0) index.value--
  }
  function next() {
    if (busy.value || !hasNext.value) return pending
    if (index.value + 1 < pages.value.length) {
      index.value++
    } else {
      pending = fetchPage(query.value.trim(), current.value.nextCursor!)
    }
    return pending
  }
  watch([query, source.generation], restart)
  onScopeDispose(() => { revision++ })
  return { items, number, hasNext, hasPrevious: computed(() => index.value > 0),
    busy, expired, next, previous, restart, ready: () => pending }
}
