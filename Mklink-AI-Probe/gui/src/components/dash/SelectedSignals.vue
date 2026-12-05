<template>
  <section ref="workspaceElement" class="selected-workspace">
    <header><strong>{{ tr('已选信号', 'Selected signals') }} · {{ paths.length }}</strong>
      <button @click="prefs.load()" :disabled="prefs.busy.value">{{ tr('刷新配置', 'Reload settings') }}</button>
    </header>
    <p v-if="prefs.error.value" role="alert">{{ prefs.error.value }}</p>
    <fieldset :disabled="!prefs.ready.value || prefs.busy.value">
      <div class="section-editor">
        <input v-model="newName" maxlength="128" :placeholder="tr('分组名称', 'Group name')" @keydown.enter.prevent="add()" />
        <button :disabled="prefs.workspace.value.groups.length >= 128" @click="add()">{{ tr('新增分组', 'New group') }}</button>
      </div>
    </fieldset>
    <div class="selected-groups">
      <section v-for="group in groups" :key="group.id" :data-watch-group="group.id" :class="{ 'drop-target': dragTarget === group.id }">
        <div class="group-heading" :title="!group.paths.length ? tr('空组：移入信号后显示波形', 'Empty: move signals here to show a plot') : undefined">
          <button :aria-label="`折叠 ${group.name}`" :aria-expanded="!group.collapsed" @click="collapse(group.id)">{{ group.collapsed ? '▸' : '▾' }}</button>
          <input type="checkbox" :checked="group.enabled > 0 && group.enabled === group.members.length"
            :disabled="samplingBusy || !group.members.length" :aria-label="tr('采集整组 ', 'Sample group ') + group.name"
            :title="tr('全选或取消本组采集', 'Enable or disable sampling for the whole group')"
            @change="toggleSampling(group.members, $event)" />
          <InlineWatchName :value="group.name" :label="`重命名分组 ${group.name}`" :commit="name => rename(group.id,name)" />
          <small :title="tr('已勾选 / 组内变量', 'Enabled / group total')">{{ group.enabled }}/{{ group.members.length }}</small>
          <button v-if="group.id !== (prefs.workspace.value.defaultGroup || groups[0].id)" :disabled="prefs.busy.value" :aria-label="`合并 ${group.name}`" @click="prefs.merge(group.id)">{{ tr('合并窗口', 'Merge plot') }}</button>
            <button :disabled="prefs.busy.value || groups[0].id === group.id" title="上移分组" @click="move(group.id,-1)">↑</button>
            <button :disabled="prefs.busy.value || groups[groups.length-1].id === group.id" title="下移分组" @click="move(group.id,1)">↓</button>
            <button :disabled="prefs.busy.value || groups.length === 1" title="删除分组，信号移入第一个分组" @click="remove(group.id)">×</button>
        </div>
        <div v-show="!group.collapsed && (!hideRows || !hidden?.has(path))" v-for="path in group.paths" :key="path" :data-watch-path="path" class="selected-signal"
          :class="{ emphasized: prefs.style(path).emphasis, 'insert-before': anchor === path && !after, 'insert-after': anchor === path && after }">
          <div class="signal-heading">
            <button class="drag-handle" :aria-label="tr('移动 ', 'Move ') + path + tr(' 到分组', ' within or between groups')" :disabled="!prefs.ready.value || prefs.busy.value" :title="tr('拖动调整顺序或移入其他分组', 'Drag to reorder or move to another group')" @pointerdown="startDrag(path,$event)" @pointermove="dragMove" @pointerup="finishDrag" @pointercancel="cancelDrag" @lostpointercapture="cancelDrag" @dragstart.prevent>⠿</button>
            <input type="checkbox" :checked="!disabledSampling?.has(path)" :disabled="samplingBusy"
              :aria-label="tr('采集 ', 'Sample ') + path" :title="tr('勾选采集此变量', 'Sample this variable')"
              @change="toggleSampling([path], $event)" />
            <button class="signal-visibility" :aria-label="`${hidden?.has(path) ? tr('显示', 'Show') : tr('隐藏', 'Hide')} ${path}`" :aria-pressed="!hidden?.has(path)" :title="hideRows ? tr('显示或隐藏已选变量', 'Show or hide a selected variable') : tr('显示或隐藏波形', 'Show or hide waveform')" @click="$emit('visibility', path, hidden?.has(path) ?? false)"><EyeOff v-if="hidden?.has(path)" :size="15" aria-hidden="true" /><Eye v-else :size="15" aria-hidden="true" /></button>
            <InlineWatchName :value="prefs.style(path).alias" :fallback="path" :title="path" :label="`重命名变量 ${path}`"
              :expanded="$slots.actions ? expandedPath === path : undefined" @actions="$emit('actions', path)"
              :commit="name => prefs.setStyle([path],{alias:name})" /><output>{{ formatValue(disabledSampling?.has(path) ? undefined : values[path]) }}</output>
            <button :aria-label="`强调 ${path}`" :aria-pressed="prefs.style(path).emphasis" @click="toggleStyle(path,'emphasis')"><b>B</b></button>
            <button :aria-label="`采样点 ${path}`" :title="tr('仅显示采样点，不连线', 'Sample points only, no lines')" :aria-pressed="prefs.style(path).renderMode === 'points'" @click="toggleStyle(path,'renderMode')">{{ tr('点','Dots') }}</button>
            <button :aria-label="`曲线设置 ${path}`" @click="configure(path)">ƒx</button>
          </div>
          <div v-if="prefs.style(path).formula && !disabledSampling?.has(path)" class="converted-value">{{ tr('计算值', 'Calculated') }}: {{ formatValue(signalFormula(prefs.style(path).formula)(Number(values[path]))) }} · {{ tr('原始值', 'Raw') }}: {{ formatValue(disabledSampling?.has(path) ? undefined : values[path]) }}</div>
          <slot v-if="expandedPath === path" name="actions" :path="path" />
        </div>
      </section>
    </div>
    <div v-if="editing" class="curve-settings" role="dialog" :aria-label="tr('曲线设置', 'Curve settings')">
      <strong>{{ editing }}</strong>
      <label>{{ tr('计算公式（x 为原始值）', 'Formula (x is the raw value)') }}<input v-model="formula" maxlength="256" aria-label="计算公式" placeholder="x * 3.3 / 4095" /></label>
      <small>{{ tr('支持 + - * / % ^、括号及 abs、sqrt、sin、cos、min、max、pow 等函数。留空显示原始值。', 'Supports + - * / % ^, parentheses, abs, sqrt, sin, cos, min, max, pow, etc. Leave empty for raw values.') }}</small>
      <label>{{ tr('曲线颜色', 'Curve color') }}<span class="color-control" :class="{ automatic: !color }">
        <span v-if="!color">{{ tr('自动配色', 'Automatic') }}</span>
        <input :value="color || undefined" type="color" aria-label="曲线颜色" @input="color = value($event)" />
      </span></label>
      <p v-if="formulaError" role="alert">{{ formulaError }}</p>
      <button :disabled="prefs.busy.value" @click="applyCurve">{{ tr('应用', 'Apply') }}</button>
      <button @click="editing = ''">{{ tr('取消', 'Cancel') }}</button>
    </div>
  </section>
</template>
<script setup lang="ts">
import { Eye, EyeOff } from '@lucide/vue'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useWatchWorkspace, type SignalStyle } from '../../composables/useWatchWorkspace'
import InlineWatchName from './InlineWatchName.vue'
import { tr } from '../../composables/useLanguage'
import { compileSignalFormula, signalFormula } from '../../lib/signalFormula'
import { domainAction, pathArg, pathsArg, boolArg, requireDomain, type DomainArgs } from '../../lib/domainActions'
const props = defineProps<{ paths: string[]; values: Record<string, number | boolean>; hidden?: ReadonlySet<string>; expandedPath?: string; hideRows?: boolean; allPaths?: string[]; disabledSampling?: ReadonlySet<string>; samplingBusy?: boolean; setSampling?: (paths: string[], enabled: boolean) => Promise<void>; viewerId?: string | null }>()
const emit = defineEmits<{ visibility: [path: string, visible: boolean]; actions: [path: string] }>()
const prefs = useWatchWorkspace(), newName = ref('')
const editing = ref(''), formula = ref(''), color = ref(''), formulaError = ref('')
let initialFormula = '', initialColor = ''
watch(() => props.paths, paths => {
  if (editing.value && !paths.includes(editing.value)) editing.value = ''
})
function configure(path: string) {
  initialFormula = prefs.style(path).formula || ''
  initialColor = prefs.curveColor(path, props.viewerId)?.toLowerCase() || ''
  formula.value = initialFormula
  color.value = initialColor
  formulaError.value = ''
  editing.value = path
}
async function applyCurve() {
  try { compileSignalFormula(formula.value) } catch (error) { formulaError.value = String(error); return }
  const patch: Partial<SignalStyle> = {}
  if (formula.value.trim() !== initialFormula) patch.formula = formula.value.trim()
  if (color.value !== initialColor) patch.color = color.value
  if (!Object.keys(patch).length || await prefs.setStyle([editing.value], patch)) editing.value = ''
}
const workspaceElement = ref<HTMLElement>(), dragTarget = ref('')
const anchor = ref(''), after = ref(false)
let drag: {path:string; pointerId:number; x:number; y:number; moved:boolean; handle:HTMLElement} | undefined
const visiblePaths = computed(() => new Set(props.paths))
const groups = computed(() => prefs.workspace.value.groups.map(group => {
  const members = (props.allPaths || props.paths).filter(path => prefs.style(path).group === group.id)
    .sort((a, b) => (prefs.style(a).order ?? Infinity) - (prefs.style(b).order ?? Infinity))
  return { ...group, members, enabled: members.filter(path => !props.disabledSampling?.has(path)).length,
    paths: props.allPaths ? members.filter(path => visiblePaths.value.has(path)) : members }
}))
async function toggleSampling(paths: string[], event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const enabled = input.checked
  const count = paths.filter(path => !props.disabledSampling?.has(path)).length
  input.checked = count === paths.length
  await props.setSampling?.(paths, enabled)
}
const formatValue = (v: number | boolean | undefined) => typeof v === 'number' ? !Number.isFinite(v) ? '—' : Number.isInteger(v) ? String(v) : v.toPrecision(7) : v === undefined ? '—' : String(v)
const value = (event: Event) => (event.target as HTMLInputElement).value
async function add(paths: string[] = []) {
  if(prefs.workspace.value.groups.length >= 128) return
  const id=crypto.randomUUID(); let name=newName.value.trim()
  if(!name) {let n=1; do {name=tr('分组 ','Group ')+n++} while(prefs.workspace.value.groups.some(g=>g.name===name))}
  const saved=await prefs.update(w => {
    w.groups.push({id, name, collapsed: false, height: 200})
    for(const path of paths) w.signals[path]={...prefs.style(path),group:id,pane:id}
  })
  if(saved) newName.value=''
  return saved
}
function toggleStyle(path: string, key: 'emphasis'|'renderMode') { void prefs.update(w=>{const current=w.signals[path] || {...prefs.style(path)}; w.signals[path]={...current,...(key==='emphasis' ? {emphasis:!current.emphasis} : {renderMode:current.renderMode==='points' ? 'line' as const : 'points' as const})} }) }
function collapse(id: string) { void prefs.update(w => { const g=w.groups.find(g=>g.id===id)!;g.collapsed=!g.collapsed }) }
function rename(id: string,name: string) { return prefs.update(w=>{const group=w.groups.find(p=>p.id===id);if(group)group.name=name || group.name}) }
function remove(id: string) { return prefs.update(w=>{w.groups=w.groups.filter(p=>p.id!==id); if(w.defaultGroup===id)w.defaultGroup=w.groups[0].id; for(const s of Object.values(w.signals)) if(s.group===id){s.group=w.groups[0].id;s.pane=s.group} }) }
function move(id: string,delta: number) { return prefs.update(w=>{const a=w.groups,index=a.findIndex(g=>g.id===id);const [item]=a.splice(index,1);a.splice(index+delta,0,item)}) }
function startDrag(path: string,event: PointerEvent) {
  if(event.button !== 0 || drag || !prefs.ready.value) return
  event.preventDefault()
  const handle=event.currentTarget as HTMLElement
  drag={path,pointerId:event.pointerId,x:event.clientX,y:event.clientY,moved:false,handle}
  handle.setPointerCapture(event.pointerId)
}
function dragMove(event: PointerEvent) {
  if(!drag || drag.pointerId !== event.pointerId) return
  if(Math.hypot(event.clientX-drag.x,event.clientY-drag.y)<5 && !drag.moved) return
  drag.moved=true
  const root=workspaceElement.value
  if(!root) return
  const bounds=root.getBoundingClientRect()
  if(event.clientX>=bounds.left && event.clientX<=bounds.right) {
    if(event.clientY<bounds.top+24 && event.clientY>=bounds.top)root.scrollTop-=12
    if(event.clientY>bounds.bottom-24 && event.clientY<=bounds.bottom)root.scrollTop+=12
  }
  const hit = root.ownerDocument.elementFromPoint(event.clientX, event.clientY)
  const target = hit?.closest<HTMLElement>('[data-watch-group]')
  const row = hit?.closest<HTMLElement>('[data-watch-path]')
  dragTarget.value = target && root.contains(target) ? target.dataset.watchGroup || '' : ''
  anchor.value = dragTarget.value && row ? row.dataset.watchPath || '' : ''
  if (row) {
    const bounds = row.getBoundingClientRect()
    after.value = event.clientY >= bounds.top + bounds.height / 2
  }
}
function finishDrag(event: PointerEvent) {
  if (!drag || drag.pointerId !== event.pointerId) return
  dragMove(event)
  const path = drag.path, id = dragTarget.value, reference = anchor.value, below = after.value
  cancelDrag()
  if (!id || reference === path || !props.paths.includes(path)) return
  const target = groups.value.find(group => group.id === id)
  if (!target) return
  const paths = target.members.filter(member => member !== path)
  const index = reference ? paths.indexOf(reference) : paths.length
  if (index < 0) return
  paths.splice(index + (reference && below ? 1 : 0), 0, path)
  if (paths.length === target.members.length && paths.every((item, i) => item === target.members[i])) return
  void prefs.update(w => {
    paths.forEach((name, order) => {
      w.signals[name] = { ...prefs.style(name), group: id, pane: id, order }
    })
  })
}
function cancelDrag() {
  const previous=drag;drag=undefined;dragTarget.value='';anchor.value=''
  if(previous?.handle.hasPointerCapture(previous.pointerId))previous.handle.releasePointerCapture(previous.pointerId)
}
function cancelDragKey(event: KeyboardEvent) { if(event.key==='Escape')cancelDrag() }
const groupArg = { type: 'string', maxLength: 128 }
function semanticCatalog() {
  return [
    domainAction('signals.refresh', 'Reload shared groups and signal styles'),
    domainAction('signals.inspect', 'Read shared groups and a page of selected signal styles', { offset: { type: 'integer', minimum: 0 }, limit: { type: 'integer', minimum: 1, maximum: 100 } }),
    domainAction('signals.group.add', 'Create a shared waveform group and optionally move signals into it', { name: { type: 'string', maxLength: 128 }, paths: pathsArg }),
    domainAction('signals.group.rename', 'Rename a shared group', { id: groupArg, name: { type: 'string', maxLength: 128 } }, ['id', 'name']),
    domainAction('signals.group.remove', 'Remove a group and move its signals into the first group', { id: groupArg }, ['id']),
    domainAction('signals.group.move', 'Move a group up or down', { id: groupArg, delta: { type: 'integer', enum: [-1, 1] } }, ['id', 'delta']),
    domainAction('signals.group.merge', 'Merge a group into the default group', { id: groupArg }, ['id']),
    domainAction('signals.group.split', 'Move a signal to a newly created group', { path: pathArg, name: { type: 'string', maxLength: 128 } }, ['path']),
    domainAction('signals.group.configure', 'Set shared group collapse or height', { id: groupArg, collapsed: boolArg, height: { type: 'integer', minimum: 80, maximum: 2000 } }, ['id']),
    domainAction('signals.style.set', 'Set signal alias, color, formula, emphasis, points or group', { paths: pathsArg, alias: { type: 'string', maxLength: 128 }, color: { type: 'string', maxLength: 7 }, formula: { type: 'string', maxLength: 256 }, emphasis: boolArg, renderMode: { type: 'string', enum: ['line', 'points'] }, group: groupArg }, ['paths']),
    domainAction('signals.visibility.set', props.hideRows ? 'Show or hide a row in this variable panel; does not change any waveform panel or sampling' : 'Show or hide a signal in this waveform view without changing sampling', { path: pathArg, visible: boolArg }, ['path', 'visible']),
  ]
}
function read() {
  return { ready: prefs.ready.value, error: prefs.error.value, groupCount: groups.value.length, groups: groups.value.slice(0, 16).map(({members, ...group}) => ({ ...group, memberCount: members.length, pathCount: group.paths.length, paths: group.paths.slice(0, 16) })), signalCount: props.paths.length, hidden: [...(props.hidden || [])].slice(0, 64), styles: Object.fromEntries(props.paths.slice(0, 32).map(path => [path, prefs.style(path)])) }
}
async function execute(action: string, args: DomainArgs = {}) {
  if (action === 'signals.inspect') {
    const paths = props.paths.slice(args.offset || 0, (args.offset || 0) + (args.limit || 100))
    return { groups: JSON.parse(JSON.stringify(prefs.workspace.value.groups)), defaultGroup: prefs.workspace.value.defaultGroup, signalCount: props.paths.length, paths, styles: Object.fromEntries(paths.map(path => [path, prefs.style(path)])) }
  }
  if (action === 'signals.refresh') { await prefs.load(); requireDomain(prefs.ready.value, prefs.error.value || 'Workspace unavailable'); return read() }
  requireDomain(prefs.ready.value, 'Workspace is not ready')
  const paths: string[] = args.paths || (args.path ? [args.path] : [])
  requireDomain(paths.every(path => path.trim()) && new Set(paths).size === paths.length, 'Signal paths must be non-empty and unique')
  requireDomain(paths.every(path => props.paths.includes(path)), 'Signal is not selected in this panel')
  const group = prefs.workspace.value.groups.find(item => item.id === args.id)
  if (action.startsWith('signals.group.') && !['signals.group.add', 'signals.group.split'].includes(action)) requireDomain(group, 'Unknown group')
  let saved: boolean | undefined = true
  if (action === 'signals.group.add' || action === 'signals.group.split') {
    requireDomain(prefs.workspace.value.groups.length < 128, 'Group limit reached')
    newName.value = args.name || (action === 'signals.group.split' ? prefs.style(args.path).alias || args.path : '')
    saved = await add(paths)
  } else if (action === 'signals.group.rename') { requireDomain(args.name.trim(), 'Group name cannot be empty'); saved = await rename(args.id, args.name) }
  else if (action === 'signals.group.remove') {
    requireDomain(prefs.workspace.value.groups.length > 1, 'Cannot remove the final group')
    saved = await remove(args.id)
  } else if (action === 'signals.group.move') {
    const index = prefs.workspace.value.groups.findIndex(item => item.id === args.id)
    requireDomain(index + args.delta >= 0 && index + args.delta < prefs.workspace.value.groups.length, 'Group is already at that edge')
    saved = await move(args.id, args.delta)
  } else if (action === 'signals.group.merge') saved = await prefs.merge(args.id)
  else if (action === 'signals.group.configure') saved = await prefs.update(w => {
    const target = w.groups.find(item => item.id === args.id)!
    if (typeof args.collapsed === 'boolean') target.collapsed = args.collapsed
    if (args.height !== undefined) target.height = args.height
  })
  else if (action === 'signals.style.set') {
    requireDomain(paths.length, 'Select at least one signal')
    if (args.color !== undefined) requireDomain(/^#[0-9a-fA-F]{6}$/.test(args.color), 'Color must be a six-digit hex value')
    if (args.formula !== undefined) compileSignalFormula(args.formula)
    if (args.group !== undefined) requireDomain(prefs.workspace.value.groups.some(item => item.id === args.group), 'Unknown target group')
    const patch = Object.fromEntries(['alias', 'color', 'formula', 'emphasis', 'renderMode', 'group'].filter(key => args[key] !== undefined).map(key => [key, args[key]]))
    saved = await prefs.setStyle(paths, patch)
  } else if (action === 'signals.visibility.set') emit('visibility', args.path, args.visible)
  else throw new Error(`Unknown signal action: ${action}`)
  requireDomain(saved, prefs.error.value || 'Workspace change was not saved')
  await nextTick()
  return read()
}
defineExpose({ catalog: semanticCatalog, read, execute })
let timer: ReturnType<typeof setInterval>
onMounted(() => { window.addEventListener('keydown',cancelDragKey); window.addEventListener('blur',cancelDrag); void prefs.load(); timer=setInterval(() => { if (!drag) void prefs.load() },3000) })
onUnmounted(() => {clearInterval(timer);cancelDrag();window.removeEventListener('keydown',cancelDragKey);window.removeEventListener('blur',cancelDrag)})
</script>
<style scoped>
.selected-workspace { border-bottom: 1px solid var(--border); min-height: 80px; overflow: auto; max-height: 55%; flex-shrink: 0; }
.curve-settings { position: fixed; z-index: 1000; top: 50%; left: 50%; transform: translate(-50%, -50%); width: min(420px, calc(100vw - 32px)); max-height: 80vh; overflow: auto; padding: 18px; background: var(--surface); box-shadow: 0 12px 48px #0008; border: 1px solid var(--accent); border-radius: 8px; display: grid; gap: 10px; }
.curve-settings label { display: grid; gap: 4px; }
.curve-settings input[type=color] { width: 48px; height: 28px; }
.color-control { position: relative; width: fit-content; }
.color-control.automatic { padding: 4px 8px; border: 1px solid var(--border); border-radius: 4px; }
.color-control.automatic:focus-within { outline: 2px solid var(--accent); }
.curve-settings .automatic input { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; }
.curve-settings strong { overflow-wrap: anywhere; }
.converted-value { padding: 3px 8px; font: 12px monospace; overflow-wrap: anywhere; }
header,.signal-heading,.section-editor { display:flex; align-items:center; gap:5px; padding:4px; }
header strong { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
button { white-space:nowrap; flex-shrink:0; }
button,input { background:var(--surface); color:var(--text); border:1px solid var(--border); border-radius:4px; padding:3px; min-width:0; }
input { width:100%; } input[type=checkbox] { width:auto; } fieldset { border:0; padding:4px; }
.section-editor input { flex:1; } .group-heading { display:flex; align-items:center; gap:6px; padding:4px; background:var(--bg); }

.drag-handle { cursor:grab; user-select:none; touch-action:none; padding:2px; border-color:transparent; }
.selected-signal { position:relative; }
.insert-before::before, .insert-after::after { content:''; position:absolute; left:2px; right:2px; height:2px; background:var(--accent); pointer-events:none; }
.insert-before::before { top:0; } .insert-after::after { bottom:0; }
.drag-handle:active { cursor:grabbing; }
.drop-target { outline:2px solid var(--accent); outline-offset:-2px; background:var(--surface); }
.hint { font-size:12px; color:var(--text-muted); margin:4px; }
button[aria-pressed=true] { color:var(--accent); border-color:var(--accent); }
button.signal-visibility { display:grid; place-items:center; width:24px; height:24px; padding:0; border:0; border-radius:0; background:transparent; color:var(--accent); cursor:pointer; }
button.signal-visibility:hover { background:color-mix(in srgb,var(--accent) 10%,transparent); }
button.signal-visibility[aria-pressed=false] { color:var(--muted); }
button.signal-visibility:focus-visible { outline:2px solid var(--accent); outline-offset:1px; }

.emphasized .signal-heading { font-weight:700; } output { font-family:monospace; max-width:28%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; } p[role=alert] { color:var(--danger,#e66); }
</style>
