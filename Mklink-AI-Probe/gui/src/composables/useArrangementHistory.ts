import { computed, shallowRef, watch, type Ref } from 'vue'
import type { DockGroup, WorkbenchLayout, WorkbenchPanel } from '../lib/workbenchLayout'

const limit = 32
type Position = Pick<WorkbenchPanel, 'id' | 'x' | 'y' | 'w' | 'h'>
interface Arrangement {
  positions: Position[]
  docks: DockGroup[]
  // Only a preset can create panels within a history. Share their definitions across
  // snapshots so the last live view survives undo, redo and session cancellation.
  additions: WorkbenchPanel[]
}

function content(layout: WorkbenchLayout) {
  return JSON.stringify([layout.closed, layout.panels.map(({ x, y, w, h, view, ...panel }) => panel)])
}

export function useArrangementHistory(layout: Ref<WorkbenchLayout>, editing: Ref<boolean>, capture: () => WorkbenchLayout) {
  const past = shallowRef<Arrangement[]>([])
  const future = shallowRef<Arrangement[]>([])
  let additions: WorkbenchPanel[] = []
  let session: { start: Arrangement; past: Arrangement[]; future: Arrangement[] } | undefined

  function snapshot(value = layout.value): Arrangement {
    return {
      positions: value.panels.map(({ id, x, y, w, h }) => ({ id, x, y, w, h })),
      docks: (value.docks || []).map(dock => ({ ...dock })),
      additions,
    }
  }
  function checkpoint() {
    session = editing.value ? { start: snapshot(), past: past.value, future: future.value } : undefined
  }
  watch(editing, checkpoint, { flush: 'sync' })

  // Loading, saving, closing a tool or editing a binding starts a new history.
  // If the user moved panels while a save was pending, keep those moves reversible.
  function reset(saved?: WorkbenchLayout) {
    additions = []
    past.value = []
    future.value = []
    checkpoint()
    if (saved && content(saved) === content(layout.value)) {
      const start = snapshot(saved)
      if (JSON.stringify(start) !== JSON.stringify(snapshot())) {
        past.value = [start]
        if (session) session.start = start
      }
    }
  }
  function record(next: WorkbenchLayout, preset = false) {
    if (!preset && content(layout.value) !== content(next)) {
      layout.value = next
      reset()
      return
    }
    past.value = [...past.value.slice(1 - limit), snapshot()]
    future.value = []
    if (preset) {
      const existing = new Set(layout.value.panels.map(panel => panel.id))
      additions = [...additions, ...next.panels.filter(panel => !existing.has(panel.id)).map(panel => ({ ...panel }))]
    }
    layout.value = next
  }
  function restore(target: Arrangement) {
    const current = layout.value
    const leaving = additions.filter(panel => !target.additions.includes(panel))
    if (leaving.length) {
      const live = capture().panels
      for (const panel of leaving) panel.view = live.find(item => item.id === panel.id)?.view
    }
    additions = target.additions
    const panels = new Map([...target.additions, ...current.panels].map(panel => [panel.id, panel]))
    layout.value = {
      ...current,
      panels: target.positions.map(position => ({ ...panels.get(position.id)!, ...position })),
      docks: target.docks.map(dock => {
        const same = current.docks?.find(group => group.id === dock.id && group.panels.join() === dock.panels.join())
        return { ...dock, active: same?.active || dock.active }
      }),
    }
  }
  function step(action: 'undo' | 'redo' | 'cancel') {
    if (action === 'cancel') {
      if (!session) return
      restore(session.start)
      past.value = session.past
      future.value = session.future
      editing.value = false
      return
    }
    const [from, to] = action === 'undo' ? [past, future] : [future, past]
    const target = from.value.at(-1)
    if (!target) return
    const previous = snapshot()
    restore(target)
    to.value = [...to.value, previous]
    from.value = from.value.slice(0, -1)
  }
  return {
    canUndo: computed(() => past.value.length > 0),
    canRedo: computed(() => future.value.length > 0),
    record, reset, step,
  }
}
