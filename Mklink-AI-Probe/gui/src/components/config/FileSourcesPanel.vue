<script setup lang="ts">
import { displayError } from '../../lib/requestError'
import { useGuiId } from '../../lib/guiAutomation'
const guiId = useGuiId()
import { computed } from 'vue'
import { FolderOpen, ScanSearch } from '@lucide/vue'
import { isSameFileSourcePath, isSymbolFilePath } from '../../lib/desktopSettings'
import type { AxlStatus } from '../../types/mklink'
import { tr } from '../../composables/useLanguage'
import { trackedSymbolPath, trackedSymbolError } from '../../lib/trackedSymbolSource'
import SymbolPathHistoryInput from './SymbolPathHistoryInput.vue'

const props = defineProps<{
  symbolPath: string
  symbolDisplayPath?: string
  connected: boolean
  symbolStatus: AxlStatus
  browsing?: boolean
  parsing?: boolean
}>()

const emit = defineEmits<{
  (event: 'update:symbolPath', value: string): void
  (event: 'select-symbol', value: string): void
  (event: 'browse-symbol'): void
  (event: 'parse'): void
}>()

const sourceMatches = computed(() => isSameFileSourcePath(
  props.symbolPath,
  props.symbolStatus.axf_path,
))
const sourcePending = computed(() => (
  props.symbolStatus.loaded
  && Boolean(props.symbolPath.trim())
  && !sourceMatches.value
))
const displayedSymbolPath = computed(() => props.symbolDisplayPath?.trim() || props.symbolPath)
const browserSymbolUpload = computed(() => Boolean(
  props.symbolDisplayPath?.trim()
  && !isSameFileSourcePath(props.symbolDisplayPath, props.symbolPath),
))
const activeSymbolPath = computed(() => (
  props.symbolStatus.display_name || (sourceMatches.value && browserSymbolUpload.value
    ? displayedSymbolPath.value
    : props.symbolStatus.axf_path)
))
const parserBackend = computed(() => {
  if (props.symbolStatus.elf_backend === 'external') return tr('外部 GNU 工具', 'External GNU tools')
  const version = props.symbolStatus.builtin_elf_version
  return `${tr('内置', 'Built-in')} pyelftools${version ? ` ${version}` : ''}`
})
</script>

<template>
  <section class="card source-panel" :aria-labelledby="guiId('file-sources-title')">
    <header class="panel-header">
      <div>
        <h2 :id="guiId('file-sources-title')">{{ tr('文件来源', 'File Sources') }}</h2>
        <span
          data-testid="symbol-source-state"
          :class="['badge', symbolStatus.loaded && !sourcePending ? 'badge-ok' : 'badge-warn']"
        >
          {{ symbolStatus.loading ? tr('后台加载中', 'Loading in background') : sourcePending ? tr('待解析', 'Pending') : symbolStatus.loaded ? tr('符号已加载', 'Symbols loaded') : tr('符号未加载', 'Symbols not loaded') }}
        </span>
      </div>
      <span v-if="symbolStatus.loaded" class="symbol-counts">
        {{ symbolStatus.variable_count || 0 }} {{ tr('个固定可读变量', 'fixed readable variables') }} · {{ symbolStatus.struct_count || 0 }} {{ tr('种结构体类型', 'struct types') }} · {{ symbolStatus.enum_count || 0 }} {{ tr('种枚举类型', 'enum types') }}
      </span>
    </header>

    <div
      v-if="symbolStatus.loaded && symbolStatus.axf_path"
      class="active-symbol-path"
      data-testid="active-symbol-path"
    >
      <span>{{ tr('当前加载', 'Loaded File') }}</span>
      <code :title="symbolStatus.axf_path || undefined">{{ activeSymbolPath }}</code>
      <template v-if="symbolStatus.image_target?.device">
        <span>{{ tr('文件标识的芯片', 'Image target') }}</span>
        <code data-testid="image-target">{{ symbolStatus.image_target.device }}</code>
        <template v-if="symbolStatus.image_target.matches_hardware === false">
          <span>{{ tr('当前硬件型号', 'Connected hardware') }}</span>
          <code data-testid="hardware-target">{{ symbolStatus.image_target.hardware_model }}</code>
        </template>
      </template>
      <span>{{ tr('解析后端', 'Parser') }}</span>
      <code data-testid="symbol-parser-backend">{{ parserBackend }}</code>
    </div>

    <div class="source-row">
      <label :for="guiId('symbol-path')">AXF / ELF</label>
      <div class="path-control">
        <SymbolPathHistoryInput
          :path="symbolPath"
          :display-path="symbolDisplayPath"
          :disabled="browsing || parsing"
          @update:path="emit('update:symbolPath', $event)"
          @select="emit('select-symbol', $event)"
        />
        <button
          class="btn icon-command"
          type="button"
          :title="tr('浏览 AXF 或 ELF 文件', 'Browse for AXF or ELF file')"
          data-testid="browse-symbol"
          data-gui-file-picker
          :disabled="browsing || parsing"
          @click="emit('browse-symbol')"
        >
          <FolderOpen :size="15" aria-hidden="true" />
          {{ tr('浏览', 'Browse') }}
        </button>
      </div>
    </div>
    <div
      data-testid="symbol-path-validation"
      :class="['path-validation', { invalid: symbolPath.trim() && !isSymbolFilePath(symbolPath) }]"
    >
      {{ !symbolPath.trim() ? tr('未配置 AXF / ELF 文件', 'No AXF / ELF file configured') : browserSymbolUpload ? (isSameFileSourcePath(trackedSymbolPath, symbolPath) ? tr(`自动跟踪 · ${displayedSymbolPath}`, `Tracking · ${displayedSymbolPath}`) : tr(`文件快照 · ${displayedSymbolPath}；重新编译后请重新选择，或输入原文件路径以自动跟踪`, `Snapshot · ${displayedSymbolPath}; reselect after rebuilding, or enter the original path for tracking`)) : isSymbolFilePath(symbolPath) ? tr('自动跟踪原文件内容变化', 'Tracking changes to the original file') : tr('仅支持 .axf、.elf 或 .out 文件', 'Only .axf, .elf, or .out files are supported') }}
    </div>
    <p v-if="browserSymbolUpload" class="hint">{{ tr('当前使用上传副本及其 SuperWatch 配置。如需桌面端的变量和分组，请输入桌面端所用 AXF/ELF 的完整路径并解析。', 'This upload has its own SuperWatch settings. To use existing desktop watches and groups, enter and parse the original AXF/ELF path.') }}</p>
    <p v-if="sourceMatches && symbolStatus.source_change" class="hint">{{ tr('已自动重载符号。调试前请确认板上运行的是对应固件。', 'Symbols reloaded automatically. Check the running firmware before debugging.') }}</p>
    <div v-if="trackedSymbolError && isSameFileSourcePath(trackedSymbolPath, symbolPath)" role="alert">{{ tr('符号文件跟踪失败：', 'Symbol file tracking failed: ') + trackedSymbolError }}</div>

    <div v-if="symbolStatus.error" class="alert alert-error">{{ displayError(symbolStatus.error) }}</div>

    <footer class="panel-actions">
      <span class="action-state" data-testid="files-auto-save">{{ tr('解析成功后自动保存。手动输入路径后按回车或点击解析符号。', 'Saved after loading. For a typed path, press Enter or click Parse Symbols.') }}</span>
      <button
        class="btn btn-primary"
        type="button"
        data-testid="parse-symbols"
        :disabled="parsing || !isSymbolFilePath(symbolPath)"
        @click="emit('parse')"
      >
        <ScanSearch :size="15" aria-hidden="true" />
        {{ parsing ? tr('解析中...', 'Parsing...') : tr('解析符号', 'Parse Symbols') }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.source-panel {
  min-height: 270px;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 22px;
}

.panel-header > div {
  display: flex;
  align-items: center;
  gap: 10px;
}

.panel-header h2 {
  font-size: 15px;
  font-weight: 600;
}

.symbol-counts,
.action-state {
  color: var(--dim);
  font-size: 12px;
}

.active-symbol-path {
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  gap: 12px;
  margin: -10px 0 18px;
  color: var(--dim);
  font-size: 11px;
}

.active-symbol-path span {
  text-align: right;
}

.active-symbol-path code {
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--muted);
  font-family: var(--font-mono);
}

.source-row {
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
}

.path-validation {
  margin: -8px 0 12px 104px;
  color: var(--dim);
  font-size: 11px;
}

.path-validation.invalid {
  color: var(--danger, #dc2626);
}

.source-row label {
  color: var(--muted);
  font-size: 13px;
  text-align: right;
}

.path-control {
  display: flex;
  gap: 8px;
  min-width: 0;
}

.icon-command,
.panel-actions .btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
}

.panel-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 20px;
  padding-left: 104px;
}

@media (max-width: 720px) {
  .panel-header {
    align-items: flex-start;
    flex-direction: column;
  }

  .source-row {
    grid-template-columns: 1fr;
    gap: 6px;
  }

  .source-row label {
    text-align: left;
  }

  .panel-actions {
    padding-left: 0;
    flex-wrap: wrap;
  }

  .path-validation {
    margin-left: 0;
  }
}
</style>
