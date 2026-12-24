import { tr } from '../composables/useLanguage'
import { validateLayout, type WorkbenchLayout } from './workbenchLayout'
import { remoteTools } from './workbenchTools'

// A remote window is pinned to one target for its entire document lifetime.
// Keep views on the engineer's side, including across dashboard remounts.
// Never send bindings to the site or restore them on a new connection.
export function createRemoteLayouts() {
  const saved = new Map<string, { layout: WorkbenchLayout; updated_at: number }>()

  function load(name = ''): WorkbenchLayout {
    const entry = saved.get(name)
    if (entry) return validateLayout(entry.layout)
    if (name) throw new Error(tr('未找到此窗口中的布局。', 'Layout not found in this window.'))
    return { version: 2, revision: 0, panels: [], docks: [] }
  }

  function save(layout: WorkbenchLayout, name = '', revision = layout.revision) {
    if (name && (!name.trim() || name.length > 80)) throw new Error(tr('请检查布局名称。', 'Check the layout name.'))
    const previous = saved.get(name)
    if (revision !== (previous?.layout.revision ?? 0)) {
      throw new Error(tr('布局已更改，请重新加载。', 'Layout changed. Reload it first.'))
    }
    if (name && !previous && saved.size - Number(saved.has('')) >= 32) {
      throw new Error(tr('当前窗口最多保存 32 个命名布局。', 'This window supports up to 32 named layouts.'))
    }
    const copy = validateLayout({ ...layout, revision: revision + 1 })
    for (const panel of [...copy.panels, ...(copy.closed ?? [])]) {
      if (panel.type === 'serial' || (panel.type === 'tool' && (!panel.source.tool || !remoteTools.includes(panel.source.tool)))) {
        throw new Error(tr('布局包含仅本机可用的面板。', 'Layout contains a local-only panel.'))
      }
    }
    saved.set(name, { layout: copy, updated_at: Date.now() / 1000 })
    return { name, revision: copy.revision }
  }

  function search(query: string) {
    const filter = query.trim().toLowerCase()
    const layouts = [...saved].filter(([name]) => name && name.toLowerCase().includes(filter))
      .map(([name, { layout, updated_at }]) => ({ name, revision: layout.revision, panel_count: layout.panels.length, updated_at }))
      .sort((a, b) => b.updated_at - a.updated_at)
    return { layouts, location: tr('仅保存在当前远程窗口，刷新或关闭后清除。', 'Stored in this remote window until refresh or close.') }
  }

  return { load, save, search }
}

export const remoteLayouts = createRemoteLayouts()
