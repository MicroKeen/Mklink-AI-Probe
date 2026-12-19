<template>
  <div class="display-options">
    <label>{{ tr('每行字节数', 'Bytes per row') }}
      <select v-model="rowWidth" class="form-select">
        <option v-for="size in [1, 2, 4, 8, 16]" :key="size" :value="size">{{ size }}</option>
      </select>
    </label>
    <label>{{ tr('解析方式', 'Interpret as') }}
      <select v-model="mode" class="form-select">
        <option value="ascii">ASCII</option>
        <option value="signed">{{ tr('有符号整数', 'Signed integer') }}</option>
        <option value="unsigned">{{ tr('无符号整数', 'Unsigned integer') }}</option>
        <option value="float">{{ tr('浮点数', 'Float') }}</option>
      </select>
    </label>
    <label v-if="mode !== 'ascii'">{{ tr('数值宽度', 'Value width') }}
      <select v-if="mode === 'float'" v-model="floatWidth" class="form-select">
        <option :value="4">float32</option><option :value="8">float64</option>
      </select>
      <select v-else v-model="integerWidth" class="form-select">
        <option v-for="size in [1, 2, 4, 8]" :key="size" :value="size">{{ size * 8 }} bit</option>
      </select>
    </label>
    <label v-if="mode !== 'ascii' && width > 1">{{ tr('字节序', 'Byte order') }}
      <select v-model="littleEndian" class="form-select">
        <option :value="true">{{ tr('小端', 'Little-endian') }}</option>
        <option :value="false">{{ tr('大端', 'Big-endian') }}</option>
      </select>
    </label>
  </div>
  <div class="hex-view" role="region" tabindex="0" :aria-label="tr('内存数据', 'Memory data')" :style="{ '--row-width': rowWidth }">
    <div class="hex-header">
      <span class="hex-addr-hdr">{{ tr('地址', 'Address') }}</span>
      <span v-for="i in rowWidth" :key="i" class="hex-byte-hdr">{{ hexByte(i - 1) }}</span>
      <span class="decoded">{{ formatName }}</span>
    </div>
    <div v-for="row in rows" :key="row.addr" class="hex-row">
      <span class="hex-addr">{{ row.addr }}</span>
      <span v-for="(byte, i) in row.bytes" :key="i" class="hex-byte"
        :class="{ zero: byte === 0, changed: changedBytes?.[row.offset + i] }">{{ hexByte(byte) }}</span>
      <span class="decoded" :class="{ 'hex-ascii': mode === 'ascii' }">
        <span v-for="(value, i) in row.values" :key="i" :class="{ changed: value.changed }"
          :title="value.text === '…' ? tr('末尾字节不足一个数值', 'Incomplete trailing value') : undefined">{{ value.text }}</span>
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { tr } from '../../composables/useLanguage'

const props = defineProps<{ dataHex: string; previousHex?: string; baseAddress?: string | number }>()
const rowWidth = ref(16)
const mode = ref<'ascii' | 'signed' | 'unsigned' | 'float'>('ascii')
const integerWidth = ref<1 | 2 | 4 | 8>(1)
const floatWidth = ref<4 | 8>(4)
const littleEndian = ref(true)
const width = computed(() => mode.value === 'float' ? floatWidth.value : integerWidth.value)
const formatName = computed(() => mode.value === 'ascii' ? 'ASCII'
  : (mode.value === 'float' ? 'float' : mode.value === 'signed' ? 'int' : 'uint') + width.value * 8)

const hexByte = (value: number) => value.toString(16).toUpperCase().padStart(2, '0')
const snapshot = computed(() => Uint8Array.from(props.dataHex.match(/../g) ?? [], byte => parseInt(byte, 16)))
const changedBytes = computed(() => {
  if (!props.previousHex || props.previousHex === props.dataHex) return null
  const count = Math.min(snapshot.value.length, Math.floor(props.previousHex.length / 2))
  const changes = new Uint8Array(count)
  for (let i = 0; i < count; i++) {
    const previous = parseInt(props.previousHex.slice(2 * i, 2 * i + 2), 16)
    if (snapshot.value[i] !== previous) changes[i] = 1
  }
  return changes
})

function decode(view: DataView, offset: number): string {
  const le = littleEndian.value
  const signed = mode.value === 'signed'
  if (mode.value === 'float') {
    const value = width.value === 4 ? view.getFloat32(offset, le) : view.getFloat64(offset, le)
    return Object.is(value, -0) ? '-0' : String(value)
  }
  switch (width.value) {
    case 1: return String(signed ? view.getInt8(offset) : view.getUint8(offset))
    case 2: return String(signed ? view.getInt16(offset, le) : view.getUint16(offset, le))
    case 4: return String(signed ? view.getInt32(offset, le) : view.getUint32(offset, le))
    case 8: return String(signed ? view.getBigInt64(offset, le) : view.getBigUint64(offset, le))
  }
}

const rows = computed(() => {
  const data = snapshot.value
  const view = new DataView(data.buffer)
  const base = Number(props.baseAddress ?? 0)
  const result = []
  for (let offset = 0; offset < data.length; offset += rowWidth.value) {
    const bytes = data.subarray(offset, offset + rowWidth.value)
    const values: { text: string; changed: boolean }[] = []
    if (mode.value === 'ascii') {
      for (let i = 0; i < bytes.length; i++) {
        const byte = bytes[i]!
        const text = byte >= 32 && byte < 127 ? String.fromCharCode(byte) : '.'
        const changed = !!changedBytes.value?.[offset + i]
        const last = values.at(-1)
        if (last && last.changed === changed) last.text += text
        else values.push({ text, changed })
      }
    } else {
      // Show each value beside its first byte, even when it spans multiple rows.
      const first = Math.ceil(offset / width.value) * width.value
      for (let i = first; i < offset + bytes.length; i += width.value) {
        values.push({
          text: i + width.value <= data.length ? decode(view, i) : '…',
          changed: !!changedBytes.value?.subarray(i, i + width.value).includes(1),
        })
      }
    }
    const addr = (base + offset).toString(16).toUpperCase().padStart(8, '0')
    result.push({ addr, offset, bytes, values })
  }
  return result
})
</script>

<style scoped>
.display-options, .display-options label { display: flex; align-items: center; gap: 6px; }
.display-options { flex-wrap: wrap; gap: 8px 16px; margin-bottom: 8px; font-size: 12px; }
.display-options select { width: auto; }
.hex-view {
  /* All rows and the sticky header span the widest decoded value. */
  display: grid;
  grid-template-columns: minmax(max-content, 1fr);
  overflow: auto;
  max-height: clamp(108px, calc(var(--app-height, 100dvh) - 360px), 64dvh);
  font: 11px/1.5 'Cascadia Code', 'Consolas', monospace;
}
.hex-header, .hex-row { display: grid; grid-template-columns: 80px repeat(var(--row-width), 22px) max-content; white-space: nowrap; }
.hex-header { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); border-bottom: 1px solid var(--border); padding-bottom: 2px; margin-bottom: 2px; }
.hex-addr, .hex-addr-hdr { position: sticky; left: 0; background: var(--surface); color: var(--info); }
.hex-byte, .hex-byte-hdr { text-align: center; }
.hex-byte.zero { color: var(--dim); }
.decoded { grid-column: -2; margin-left: 8px; display: flex; gap: 2ch; white-space: pre; color: var(--muted); }
.decoded.hex-ascii { gap: 0; }
.hex-byte.changed, .decoded .changed { color: var(--danger); }
</style>
