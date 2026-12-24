import { effectScope, nextTick, ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { useSymbolSearch } from './useSymbolSearch'
import type { SymbolDescriptor } from '../types/mklink'

const field = (path: string) => ({ path } as SymbolDescriptor)
const page = (path: string, nextCursor: string | null) => ({ items: [field(path)], nextCursor })

describe('symbol search continuation', () => {
  it('follows a single-use cursor once, navigates cached pages and resets on generation changes', async () => {
    const scope = effectScope()
    const query = ref('')
    const generation = ref(1)
    const searchSymbols = vi.fn()
      .mockResolvedValueOnce(page('axes[0]', 'continue'))
      .mockResolvedValueOnce(page('axes[2]', null))
      .mockResolvedValueOnce(page('axes[9]', null))
    const search = scope.run(() => useSymbolSearch(query, { generation, searchSymbols }, vi.fn()))!
    query.value = 'axes'
    await nextTick()
    await search.ready()
    expect(search.hasNext.value).toBe(true)
    await Promise.all([search.next(), search.next()])
    expect(searchSymbols).toHaveBeenLastCalledWith('axes', 'continue')
    expect(search.items.value[0].path).toBe('axes[2]')
    expect(search.number.value).toBe(2)
    search.previous()
    expect(search.items.value[0].path).toBe('axes[0]')
    await search.next()
    expect(searchSymbols).toHaveBeenCalledTimes(2)
    generation.value++
    await nextTick()
    await search.ready()
    expect(search.items.value[0].path).toBe('axes[9]')
    expect(search.hasPrevious.value).toBe(false)
    scope.stop()
  })

  it('rejects late pages and supports a fresh query after cursor expiry', async () => {
    const scope = effectScope()
    const query = ref('')
    const error = vi.fn()
    let complete!: (value: ReturnType<typeof page>) => void
    const searchSymbols = vi.fn()
      .mockResolvedValueOnce(page('axes[0]', 'old'))
      .mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
      .mockResolvedValueOnce(page('speed', 'new'))
      .mockRejectedValueOnce(new Error('expired'))
      .mockResolvedValueOnce(page('speed', null))
    const search = scope.run(() => useSymbolSearch(query, { generation: ref(1), searchSymbols }, error))!
    query.value = 'axes'
    await nextTick()
    await search.ready()
    const old = search.next()
    query.value = 'speed'
    await nextTick()
    await search.ready()
    complete(page('axes[1]', null))
    await old
    expect(search.items.value[0].path).toBe('speed')
    await search.next()
    expect(error).toHaveBeenCalledWith('expired')
    expect(search.expired.value).toBe(true)
    await search.restart()
    expect(search.expired.value).toBe(false)
    expect(search.hasNext.value).toBe(false)
    scope.stop()
  })
})
