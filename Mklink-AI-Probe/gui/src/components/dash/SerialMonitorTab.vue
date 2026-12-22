<template>
  <div class="serial-assistant" role="region" tabindex="0" :aria-label="tr('串口助手', 'Serial Assistant')">
    <div class="serial-config-row">
      <label>
        <span>{{ tr('端口', 'Port') }}</span>
        <select v-model="portName" :title="portName" :disabled="starting || stopping || ymodemStarting || readingBaudrates">
          <option v-for="port in selectablePorts" :key="port.device" :value="port.device">
            {{ uartPortLabel(port) }}
          </option>
        </select>
      </label>
      <button
        type="button" class="icon-action" :title="tr('刷新串口', 'Refresh ports')"
        :aria-label="tr('刷新串口', 'Refresh ports')" :disabled="running || refreshingPorts || readingBaudrates || ymodemActive || ymodemStarting"
        @click="refreshPorts"
      ><RefreshCw :size="15" :class="{ spinning: refreshingPorts }" /></button>
      <label>
        <span>{{ tr('波特率', 'Baud Rate') }}</span>
        <select
          v-model.number="baudrate" data-testid="serial-baudrate"
          :aria-invalid="validBaudrate === null"
          :title="baudrateSourceLabel"
          :disabled="running || starting || stopping || readingBaudrates || ymodemActive || ymodemStarting"
        >
          <option v-for="rate in baudrates" :key="rate" :value="rate">{{ rate }}</option>
          <option v-if="running && !baudrates.includes(baudrate)" :value="baudrate" disabled>
            {{ baudrate }} · {{ tr('当前会话', 'Current session') }}
          </option>
        </select>
      </label>
      <button v-if="canReadBaudrates"
        type="button" class="btn baud-read" data-testid="serial-read-baudrates"
        :disabled="running || starting || stopping || readingBaudrates || refreshingPorts || ymodemActive || ymodemStarting"
        @click="readBaudrates"
      >{{ readingBaudrates ? tr('读取中', 'Reading') : tr('读取下载器档位', 'Read Probe Baud Rates') }}</button>
      <label>
        <span>{{ tr('数据位', 'Data Bits') }}</span>
        <select v-model="databits" :disabled="running || starting || stopping || ymodemActive || ymodemStarting">
          <option :value="8">8</option><option :value="7">7</option>
        </select>
      </label>
      <label>
        <span>{{ tr('停止位', 'Stop Bits') }}</span>
        <select v-model="stopbits" :disabled="running || starting || stopping || ymodemActive || ymodemStarting">
          <option :value="1">1</option><option :value="2">2</option>
        </select>
      </label>
      <label>
        <span>{{ tr('校验', 'Parity') }}</span>
        <select v-model="parity" :disabled="running || starting || stopping || ymodemActive || ymodemStarting">
          <option value="N">{{ tr('无', 'None') }}</option>
          <option value="E">{{ tr('偶', 'Even') }}</option>
          <option value="O">{{ tr('奇', 'Odd') }}</option>
        </select>
      </label>
      <button
        v-if="!running" type="button" class="btn btn-primary"
        :disabled="starting || readingBaudrates || !portName || validBaudrate === null"
        @click="doStart"
      >{{ starting ? tr('启动中', 'Starting') : tr('打开串口', 'Open Port') }}</button>
      <button v-else type="button" class="btn btn-danger" :disabled="stopping || ymodemActive || ymodemStarting" @click="doStop">
        {{ stopping ? tr('停止中', 'Stopping') : tr('关闭串口', 'Close Port') }}
      </button>
      <button
        type="button" class="serial-extensions-toggle" :class="{ active: extensionsOpen }"
        :aria-expanded="extensionsOpen" :aria-controls="guiId('serial-extensions')"
        @click="extensionsOpen = !extensionsOpen"
      >
        <SlidersHorizontal :size="14" />{{ tr('扩展功能', 'Extensions') }}
        <span v-if="extensionsStatus" class="extensions-status">{{ extensionsStatus }}</span>
        <ChevronDown :size="14" :class="{ rotated: extensionsOpen }" />
      </button>
    </div>
    <SetupHint
      v-if="portsLoaded && !ports.length && !running"
      kind="info"
      :message="tr('未检测到可用串口。串口助手可独立于 MKLink 设备使用。', 'No serial ports detected. Serial Assistant works independently of the MKLink device.')"
      :primary-label="tr('刷新串口', 'Refresh Ports')"
      :busy="refreshingPorts"
      @primary="refreshPorts"
    />

    <div v-show="extensionsOpen" :id="guiId('serial-extensions')" class="serial-extensions">
    <SerialAutomationPanel
      :model-value="automation" :locked="running || starting || stopping"
      :port="portName" :frame="latestFrames[portName]" @update:model-value="editAutomation"
    />

    <SerialRecordingPanel v-if="!IS_REMOTE" :status="recording" :running="running && !stopping" :port="portName"
      :busy="recordingBusy" :error="recordingError" @start="startRecording" @stop="stopRecording" />

    <SerialSequencePanel :statuses="sequences" :port="portName" :running="running && !stopping"
      :busy="sequenceBusy" :error="sequenceError" @start="startSequence" @stop="stopSequence" />

    <SerialSendExtras :port="portName" :ports="activeConfigs.map(item => String(item.port))"
      :running="running && !stopping" :file-active="sequences[portName]?.active === true" :busy="extrasBusy"
      :error="extrasError" :notice="extrasNotice" :results="broadcastResults" @broadcast="broadcast" @file="sendRawFile" />
    </div>

    <div class="serial-toolbar">
      <div class="view-mode-switch" role="group" :aria-label="tr('显示模式', 'Display mode')">
        <button
          data-testid="serial-log-mode" type="button" :class="{ active: viewMode === 'log' }"
          :aria-pressed="viewMode === 'log'" :disabled="ymodemActive" @click="setViewMode('log')"
        ><ScrollText :size="14" /><span>{{ tr('收发', 'Traffic') }}</span></button>
        <button
          data-testid="serial-terminal-mode" type="button" :class="{ active: viewMode === 'terminal' }"
          :aria-pressed="viewMode === 'terminal'" @click="setViewMode('terminal')"
        ><SquareTerminal :size="14" /><span>{{ tr('终端', 'Terminal') }}</span></button>
      </div>
      <button v-if="viewMode === 'terminal'" type="button" class="btn"
        :aria-label="tr('查找终端文本', 'Find terminal text')" :title="tr('查找终端文本', 'Find terminal text') + ' (Ctrl+F / ⌘F)'"
        @click="terminalPanel?.openSearch()"><Search :size="14" /></button>
      <LogDisplayControls
        v-if="viewMode === 'log'" :id-prefix="guiId('serial')"
        v-model:mode="logDisplayMode" v-model:show-timestamp="showLogTimestamp"
      />
      <div class="serial-metrics">
        <span>RX {{ stats.rx_count }} / {{ stats.rx_bytes }} B</span>
        <span>TX {{ stats.tx_count }} / {{ stats.tx_bytes }} B</span>
        <span>{{ stats.bytes_per_sec }} B/s</span>
        <span>{{ tr('缓存', 'Buffer') }} {{ activeTelemetry?.bufferedSamples ?? 0 }}</span>
        <span>{{ tr('缺批次（传输/后台）', 'Missing batches (link/backend)') }} {{ activeTelemetry?.transportDroppedBatches ?? 0 }}/{{ activeTelemetry?.backendDroppedBatches ?? 0 }}</span>
        <span :class="{ 'status-error': currentPortStatus.startsWith('error:') }">
          {{ tr('端口', 'Port') }} {{ portName || '--' }} · {{ localizedPortStatus }}
        </span>
      </div>

      <button
        type="button" class="icon-action clear-action"
        :title="viewMode === 'terminal' ? tr('清除终端', 'Clear terminal') : tr('清除日志', 'Clear log')"
        :aria-label="viewMode === 'terminal' ? tr('清除终端', 'Clear terminal') : tr('清除日志', 'Clear log')"
        @click="clearVisibleOutput"
      ><Trash2 :size="15" /></button>
    </div>

    <div v-if="runtimeError" class="runtime-error" role="alert">{{ displayError(runtimeError) }}</div>
    <div v-if="activeTelemetry?.transportDroppedBatches || activeTelemetry?.backendDroppedBatches"
      class="runtime-error" role="status" data-testid="serial-gap">
      {{ tr('当前视图的数据有缺口。请对照原始记录或发送端的帧序号，确认后再继续分析。上方数字按批次统计，无法据此判断串口线上丢了多少字节。',
            'This view has data gaps. Check the recording or sender sequence numbers. The counters show missing batches, not byte loss on the serial line.') }}
    </div>

    <div class="serial-file-tools">
      <div class="ymodem-bar" data-testid="serial-ymodem">
        <strong>YMODEM</strong>
        <label class="ymodem-file-button" :class="{ disabled: ymodemActive || ymodemStarting }">
          {{ tr('选择文件', 'Choose file') }}
          <input
            data-testid="serial-ymodem-file" type="file"
            :disabled="ymodemActive || ymodemStarting" @change="chooseYmodemFile"
          >
        </label>
        <button
          v-if="!ymodemActive" data-testid="serial-ymodem-start" type="button" class="btn btn-primary ymodem-start-button"
          :disabled="ymodemStarting || !ymodemFile || !transmitEnabled" @click="startYmodem"
        >{{ ymodemStarting ? tr('准备中…', 'Preparing…') : tr('发送文件', 'Send file') }}</button>
        <button
          v-else data-testid="serial-ymodem-cancel" type="button" class="btn btn-danger"
          :disabled="ymodemCancelling" @click="cancelYmodem"
        >{{ ymodemCancelling ? tr('取消中…', 'Cancelling…') : tr('取消', 'Cancel') }}</button>
        <span class="ymodem-file-name" :title="ymodemFile?.name || ''">
          {{ ymodemFile ? `${ymodemFile.name} · ${ymodemFile.size} B` : tr('未选择文件', 'No file selected') }}
        </span>
        <progress v-if="ymodemStatus.transfer_id" :value="ymodemStatus.percent" max="100" />
        <span v-if="ymodemStatus.transfer_id" class="ymodem-progress">
          {{ ymodemStatus.percent }}% · {{ ymodemStatus.sent_bytes }}/{{ ymodemStatus.total_bytes }} B
        </span>
      </div>

      <TrafficLogControls v-if="!IS_REMOTE" ref="trafficControls" kind="serial" @state="setReplay" @reset="resetReplay" @batch="appendReplay" />
    </div>
    <VirtualLogPanel
      v-if="viewMode === 'log'" ref="logPanel" class="serial-log"
      :display-mode="logDisplayMode" :show-timestamp="showLogTimestamp"
    />
    <div v-else class="serial-terminal-shell">
      <RttTerminalPanel
        ref="terminalPanel" :input-enabled="transmitEnabled"
        :aria-label="tr('串口终端', 'Serial terminal')" @input="queueTerminalInput"
      />
    </div>

    <RttTransmitBar
      :id-prefix="guiId('serial')" :enabled="transmitEnabled" :settings="transmitSettings"
      :send="sendSerial" @settings-change="persistTransmitSettings"
    />
  </div>
</template>

<script setup lang="ts">
import { displayError, requestError } from '../../lib/requestError'
import { frontendFetch as fetch } from '../../lib/frontendControl'

import { useGuiId } from '../../lib/guiAutomation'
const guiId = useGuiId()
import TrafficLogControls from './TrafficLogControls.vue'
import { trafficBytes, TrafficTextDecoder, type TrafficFrame } from '../../lib/trafficReplay'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronDown, RefreshCw, ScrollText, Search, SlidersHorizontal, SquareTerminal, Trash2 } from '@lucide/vue'
import { useBinaryStream } from '../../composables/useBinaryStream'
import { useUartBaudrates } from '../../composables/useUartBaudrates'
import { useMklinkApi } from '../../composables/useMklinkApi'
import { useToast } from '../../composables/useToast'
import { tr } from '../../composables/useLanguage'
import type { DesktopSettings } from '../../lib/desktopSettings'
import { toHexPayload } from '../../lib/rttTransmit'
import {
  loadSerialAssistantSettings,
  saveSerialAssistantSettings,
  type SerialAssistantSettings,
} from '../../lib/serialAssistantSettings'
import type { PortInfo } from '../../types/mklink'
import { orderUartPorts, uartPortLabel } from '../../lib/uartPortOptions'
import RttTerminalPanel from './RttTerminalPanel.vue'
import LogDisplayControls, { type LogDisplayMode } from './LogDisplayControls.vue'
import RttTransmitBar from './RttTransmitBar.vue'
import SetupHint from './SetupHint.vue'
import VirtualLogPanel, { type VirtualLogInput } from './VirtualLogPanel.vue'
import { API_BASE, IS_REMOTE } from '../../lib/runtimeEndpoint'
import SerialAutomationPanel, { type SerialAutomation, type SerialParsedFrame } from './SerialAutomationPanel.vue'

import SerialRecordingPanel, { type SerialRecordingStatus, type SerialRecordingRequest } from './SerialRecordingPanel.vue'

import SerialSequencePanel, { type SerialSequenceStatus, type SerialSequenceRequest } from './SerialSequencePanel.vue'

import SerialSendExtras, { type BroadcastResult } from './SerialSendExtras.vue'

interface SerialStatus {
  send_sequences?: Record<string, SerialSequenceStatus>
  recording?: SerialRecordingStatus
  running?: boolean
  ports?: Record<string, string>
  config?: Array<Record<string, unknown>>
  stats?: typeof stats.value
  ymodem?: YmodemStatus
  automation?: SerialAutomation
  latest_frames?: Record<string, SerialParsedFrame>
  session?: string | null
}

interface YmodemStatus {
  transfer_id: number
  state: 'idle' | 'running' | 'completed' | 'failed' | 'cancelled'
  active: boolean
  phase: string
  port: string
  filename: string
  sent_bytes: number
  total_bytes: number
  percent: number
  block: number
  retries: number
  error: string
}

interface YmodemTraceEntry {
  seq: number
  transfer_id: number
  timestamp: number
  port: string
  direction: 'TX' | 'RX'
  size: number
  hex: string
}

interface YmodemTracePage {
  transfer_id: number
  entries: YmodemTraceEntry[]
  next_seq: number
  dropped: number
}

const idleYmodemStatus = (): YmodemStatus => ({
  transfer_id: 0, state: 'idle', active: false, phase: 'idle', port: '', filename: '',
  sent_bytes: 0, total_bytes: 0, percent: 0, block: 0, retries: 0, error: '',
})

const toast = useToast()
const { listUartPorts: fetchPorts } = useMklinkApi()
const logBinary = useBinaryStream('serial', {
  capacity: 5000, channelCount: 1, decoderMode: 'serial-log',
})
const terminalBinary = useBinaryStream('serial', {
  capacity: 64 * 1024, channelCount: 1, decoderMode: 'serial-terminal',
})
const ports = ref<PortInfo[]>([])
const portName = ref('')
const { baudrates, baudrateSourceLabel, canReadBaudrates, readingBaudrates, readBaudrates } = useUartBaudrates(
  ports, portName, () => running.value || starting.value || stopping.value || refreshingPorts.value || ymodemActive.value || ymodemStarting.value,
)
const activeConfigs = ref<Array<Record<string, unknown>>>([])
const selectablePorts = computed(() => running.value
  ? activeConfigs.value.map(item => ports.value.find(port => port.device === item.port) ?? { device: String(item.port), description: '' }) : ports.value)
let displayedSource = ''
watch(portName, port => {
  logBinary.selectSerialPort(port)
  terminalBinary.selectSerialPort(port)
  displayedSource = ''
  if (!replaying.value) {
    logPanel.value?.clear()
    terminalPanel.value?.clear()
  }
  const config = activeConfigs.value.find(item => item.port === port)
  if (config) {
    baudrate.value = Number(config.baudrate)
    databits.value = Number(config.databits)
    stopbits.value = Number(config.stopbits)
    parity.value = String(config.parity)
  }
}, { flush: 'sync' })
const baudrate = ref(115200)
const databits = ref(8)
const stopbits = ref(1)
const parity = ref('N')
const replaying = ref(false)
const trafficControls = ref<InstanceType<typeof TrafficLogControls>>()
let replayDecoder = new TrafficTextDecoder()
function resetReplay() {
  replayDecoder = new TrafficTextDecoder('utf-8')
  logPanel.value?.clear(); terminalPanel.value?.clear()
}
function setReplay(active: boolean) {
  replaying.value = active
  terminalInput = ''
  if (active) detachBinaryStreams(); else syncBinaryStream()
}
function appendReplay(frames: TrafficFrame[]) {
  const entries: VirtualLogInput[] = []
  let terminal = ''
  for (const frame of frames) {
    const text = replayDecoder.decode(frame), raw = trafficBytes(frame)
    entries.push({time: frame.time, level: frame.direction === 'RX' ? 'data' : 'warning', label: frame.direction, text, raw})
    if (frame.direction === 'RX') {
      terminal += text

    }
  }
  logPanel.value?.append(entries)
  if (terminal) terminalPanel.value?.write(terminal)
}
const running = ref(false)
const starting = ref(false)
const stopping = ref(false)
const refreshingPorts = ref(false)
const portsLoaded = ref(false)
const stats = ref({ rx_count: 0, tx_count: 0, rx_bytes: 0, tx_bytes: 0, bytes_per_sec: 0 })
const portStatuses = ref<Record<string, string>>({})
const runtimeError = ref('')
const recording = ref<SerialRecordingStatus>({ state: 'idle', active: false })
const recordingBusy = ref(false), recordingError = ref('')
const sequences = ref<Record<string, SerialSequenceStatus>>({})
const sequenceBusy = ref(false), sequenceError = ref('')
const extrasBusy = ref(false), extrasError = ref(''), extrasNotice = ref('')
const broadcastResults = ref<Record<string, BroadcastResult> | null>(null)
const automation = ref<SerialAutomation>({ profile: null, rules: [] })
const extensionsOpen = ref(false)
const extensionsStatus = computed(() => {
  if (recordingError.value || recording.value.error || sequenceError.value || extrasError.value
    || Object.values(sequences.value).some(sequence => sequence.error)) return tr('需查看', 'Check status')
  const labels = []
  if (recording.value.active) labels.push(tr('记录中', 'Recording'))
  if (Object.values(sequences.value).some(sequence => sequence.active)) labels.push(tr('队列执行中', 'Sequence running'))
  if (running.value && (automation.value.profile || automation.value.rules.length)) labels.push(tr('协议已启用', 'Protocol enabled'))
  return labels.join(' · ')
})
const automationEdited = ref(false)
const latestFrames = ref<Record<string, SerialParsedFrame>>({})
function editAutomation(value: SerialAutomation): void {
  if (running.value || starting.value || stopping.value) return
  automation.value = value
  automationEdited.value = true
  latestFrames.value = {}
}
const viewMode = ref<'log' | 'terminal'>('terminal')
const logDisplayMode = ref<LogDisplayMode>('text')
const showLogTimestamp = ref(true)
const logPanel = ref<InstanceType<typeof VirtualLogPanel> | null>(null)
const terminalPanel = ref<InstanceType<typeof RttTerminalPanel> | null>(null)
// Keep a remote operator's send history out of the local device's presets.
const serialStorage = IS_REMOTE ? { getItem: () => null, setItem: () => {} } : localStorage
const serialSettings = ref<SerialAssistantSettings>(loadSerialAssistantSettings(serialStorage))
const ymodemFile = ref<File | null>(null)
const ymodemStatus = ref<YmodemStatus>(idleYmodemStatus())
const ymodemStarting = ref(false)
const ymodemCancelling = ref(false)
const terminalEncoder = new TextEncoder()
let statusTimer: ReturnType<typeof setTimeout> | null = null
let ymodemTimer: ReturnType<typeof setTimeout> | null = null
let disposed = false
let terminalInput = ''
let terminalInputTimer: ReturnType<typeof setTimeout> | null = null
let terminalSendChain = Promise.resolve()
let reportedPortError = ''
let attachedMode: 'log' | 'terminal' | null = null
let lastYmodemTerminalKey = ''
let reportedYmodemFinal = 0
let ymodemTraceCursor = 0
let ymodemTraceTransferId = 0
let observedSerialSession: string | null = null

const currentPortStatus = computed(() => portStatuses.value[portName.value] || (running.value ? 'opening' : 'closed'))
const validBaudrate = computed(() => {
  const value = String(baudrate.value).trim()
  if (!/^\d+$/.test(value)) return null
  const parsed = Number(value)
  return Number.isSafeInteger(parsed) && parsed > 0 && (running.value || baudrates.value.includes(parsed)) ? parsed : null
})
watch([baudrates, running, portName], () => {
  if (!running.value && !baudrates.value.includes(baudrate.value)) {
    baudrate.value = baudrates.value.includes(115200) ? 115200 : baudrates.value[0]!
  }
})
const localizedPortStatus = computed(() => {
  const status = currentPortStatus.value
  if (status === 'open') return tr('已打开', 'Open')
  if (status === 'opening' || status === 'closed' && running.value) return tr('打开中', 'Opening')
  if (status === 'closed') return tr('已关闭', 'Closed')
  if (status === 'error: port is busy or unavailable') return tr('端口被占用或不可用', 'Port is busy or unavailable')
  return status
})
const ymodemActive = computed(() => ymodemStatus.value.active)
const transmitEnabled = computed(() => (
  !replaying.value && running.value && currentPortStatus.value === 'open'
  && !(ymodemActive.value && ymodemStatus.value.port === portName.value) && !ymodemStarting.value
))
const activeTelemetry = computed(() => (
  viewMode.value === 'log' ? logBinary.telemetry.value : terminalBinary.telemetry.value
))
const transmitSettings = computed<DesktopSettings>(() => ({
  version: 1,
  symbolPath: '',
  rttAddress: '',
  rttEncoding: 'utf-8',
  transmitMode: serialSettings.value.transmitMode,
  lineEnding: serialSettings.value.lineEnding,
  sendHistory: serialSettings.value.sendHistory.map(entry => ({ ...entry })),
}))


async function requestJson(path: string, init?: RequestInit): Promise<any> {
  const response = await fetch(`${API_BASE}${path}`, init)
  let payload: unknown = null
  try { payload = await response.json() } catch { /* empty response */ }
  if (!response.ok) throw new Error(requestError(payload, response.status, 'UART'))
  return payload
}

async function refreshPorts(): Promise<void> {
  if (refreshingPorts.value) return
  refreshingPorts.value = true
  try {
    ports.value = orderUartPorts(await fetchPorts(), 'mklink_uart')
    if (!running.value && (!portName.value || !ports.value.some(port => port.device === portName.value))) {
      portName.value = ports.value[0]?.device || ''
    }
  } catch (caught) {
    toast.error(caught instanceof Error ? caught.message : String(caught))
  } finally {
    refreshingPorts.value = false
    portsLoaded.value = true
  }
}

function applyStatus(status: SerialStatus): void {
  if (status.session && status.session !== observedSerialSession) {
    observedSerialSession = status.session
    runtimeError.value = ''
  }
  if (status.send_sequences) sequences.value = status.send_sequences
  if (status.recording) recording.value = status.recording
  running.value = status.running === true
  if (running.value || !automationEdited.value) {
    if (status.automation) automation.value = status.automation
    latestFrames.value = status.latest_frames || {}
    if (running.value) automationEdited.value = false
  }
  if (status.stats) stats.value = status.stats
  portStatuses.value = status.ports || {}
  if (status.ymodem) {
    applyYmodemStatus(status.ymodem)
    if (status.ymodem.active && ymodemTimer === null && !disposed) {
      ymodemTimer = setTimeout(pollYmodemStatus, 0)
    }
  }
  activeConfigs.value = status.config || []
  const config = activeConfigs.value.find(item => item.port === portName.value) || activeConfigs.value[0]
  if (running.value && config) {
    if (typeof config.port === 'string') portName.value = config.port
    if (typeof config.baudrate === 'number') baudrate.value = config.baudrate
    if (typeof config.databits === 'number') databits.value = config.databits
    if (typeof config.stopbits === 'number') stopbits.value = config.stopbits
    if (typeof config.parity === 'string') parity.value = config.parity
  }
  const portError = Object.values(portStatuses.value).find(value => value.startsWith('error:')) || ''
  if (portError && portError !== reportedPortError) {
    reportedPortError = portError
    toast.error(tr('串口打开失败：', 'Failed to open serial port: ') + (
      portError === 'error: port is busy or unavailable'
        ? tr('端口被占用或不可用', 'port is busy or unavailable')
        : portError.replace(/^error:\s*/, '')
    ))
  } else if (!portError) {
    reportedPortError = ''
  }
  syncBinaryStream()
}

function transferError(reason: string): string {
  if (/timeout waiting for|receiver rejected/i.test(reason)) return tr(
    '接收端未及时确认。请检查串口参数、接线和接收模式，重新传输前先核对设备状态。',
    'Check serial settings, wiring and receiver mode. Verify device state before another transfer. ',
  ) + reason
  return displayError(reason)
}

function ymodemLine(status: YmodemStatus): string {
  if (status.phase === 'waiting') return tr('[YMODEM] 等待接收端发送 C…', '[YMODEM] Waiting for receiver C…')
  if (status.phase === 'transferring') return tr(
    `[YMODEM] 正在传输 ${status.percent}%（${status.sent_bytes}/${status.total_bytes} B）`,
    `[YMODEM] Transferring ${status.percent}% (${status.sent_bytes}/${status.total_bytes} B)`,
  )
  if (status.phase === 'retrying') return tr(
    `[YMODEM] 第 ${status.block} 块重试 ${status.retries}`,
    `[YMODEM] Retrying block ${status.block}, attempt ${status.retries}`,
  )
  if (status.phase === 'finishing') return tr('[YMODEM] 正在完成协议收尾…', '[YMODEM] Finishing transfer…')
  if (status.phase === 'cancelling') return tr('[YMODEM] 正在取消…', '[YMODEM] Cancelling…')
  if (status.state === 'completed') return tr('[YMODEM] 传输完成，等待设备重启。', '[YMODEM] Transfer complete; waiting for device reboot.')
  if (status.state === 'cancelled') return tr(`[YMODEM] 已取消：${status.error}`, `[YMODEM] Cancelled: ${status.error}`)
  if (status.state === 'failed') return tr('[YMODEM] 失败：', '[YMODEM] Failed: ') + transferError(status.error)
  return ''
}

function ymodemTerminalKey(status: YmodemStatus): string {
  if (!status.transfer_id) return ''
  if (status.phase === 'transferring') {
    return `${status.transfer_id}:transferring:${Math.floor(status.percent / 10)}`
  }
  if (status.phase === 'retrying') {
    return `${status.transfer_id}:retrying:${status.block}:${status.retries}`
  }
  return `${status.transfer_id}:${status.state}:${status.phase}`
}

function applyYmodemStatus(status: YmodemStatus): void {
  if (status.transfer_id && status.transfer_id !== ymodemTraceTransferId) {
    ymodemTraceTransferId = status.transfer_id
    ymodemTraceCursor = 0
  }
  ymodemStatus.value = { ...status }
  const line = ymodemLine(status)
  const terminalKey = line ? ymodemTerminalKey(status) : ''
  if (terminalKey && terminalKey !== lastYmodemTerminalKey) {
    lastYmodemTerminalKey = terminalKey
    terminalPanel.value?.write(`\r\n${line}\r\n`)
  }
  if (!status.active && status.transfer_id && reportedYmodemFinal !== status.transfer_id) {
    ymodemCancelling.value = false
    reportedYmodemFinal = status.transfer_id
    if (status.state === 'completed') toast.success(tr('YMODEM 文件传输完成', 'YMODEM file transfer completed'))
    else if (status.state === 'failed') toast.error(tr('YMODEM 传输失败：', 'YMODEM transfer failed: ') + transferError(status.error))
    else if (status.state === 'cancelled') toast.info(tr('YMODEM 传输已取消', 'YMODEM transfer cancelled'))
  }
}

function formatTraceTime(timestamp: number): string {
  const date = new Date(timestamp * 1000)
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}:${String(date.getSeconds()).padStart(2, '0')}.${String(date.getMilliseconds()).padStart(3, '0')}`
}

function ymodemTraceText(entry: YmodemTraceEntry): string {
  const bytes = entry.hex.trim().split(/\s+/).filter(Boolean)
  const color = entry.direction === 'TX' ? '\u001b[36m' : '\u001b[32m'
  const lines: string[] = []
  for (let offset = 0; offset < bytes.length; offset += 32) {
    const chunk = bytes.slice(offset, offset + 32).join(' ')
    const heading = `[${formatTraceTime(entry.timestamp)} YMODEM ${entry.direction} ${entry.size} B +0x${offset.toString(16).toUpperCase().padStart(4, '0')}]`
    lines.push(`${color}${heading}\u001b[0m ${chunk}`)
  }
  return `\r\n${lines.join('\r\n')}\r\n`
}

function applyYmodemTrace(page: YmodemTracePage): void {
  if (page.transfer_id && page.transfer_id !== ymodemTraceTransferId) {
    ymodemTraceTransferId = page.transfer_id
    ymodemTraceCursor = 0
  }
  if (page.dropped > 0) {
    terminalPanel.value?.write(tr(
      `\r\n[YMODEM TRACE] ${page.dropped} 条早期记录已被覆盖。\r\n`,
      `\r\n[YMODEM TRACE] ${page.dropped} earlier records were overwritten.\r\n`,
    ))
  }
  for (const entry of page.entries || []) {
    if (entry.seq <= ymodemTraceCursor) continue
    terminalPanel.value?.write(ymodemTraceText(entry))
    ymodemTraceCursor = entry.seq
  }
  ymodemTraceCursor = Math.max(ymodemTraceCursor, page.next_seq || 0)
}

function chooseYmodemFile(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] || null
  runtimeError.value = ''
  if (!file) {
    ymodemFile.value = null
    return
  }
  const filenameBytes = terminalEncoder.encode(file.name).length
  if (!file.size) {
    runtimeError.value = tr('YMODEM 文件不能为空', 'YMODEM file cannot be empty')
  } else if (file.size > 32 * 1024 * 1024) {
    runtimeError.value = tr('YMODEM 文件不能超过 32 MiB', 'YMODEM file cannot exceed 32 MiB')
  } else if (filenameBytes > 31) {
    runtimeError.value = tr('YMODEM 文件名不能超过 31 个 UTF-8 字节', 'YMODEM filename cannot exceed 31 UTF-8 bytes')
  }
  if (runtimeError.value) {
    ymodemFile.value = null
    input.value = ''
    toast.error(runtimeError.value)
    return
  }
  ymodemFile.value = file
}

async function pollYmodemStatus(): Promise<void> {
  if (ymodemTimer !== null) {
    clearTimeout(ymodemTimer)
    ymodemTimer = null
  }
  let tracePending = false
  try {
    applyYmodemStatus(await requestJson('/api/dash/serial/ymodem/status'))
    const tracePage = await requestJson(
      `/api/dash/serial/ymodem/trace?after=${ymodemTraceCursor}&limit=128`,
    ) as YmodemTracePage
    applyYmodemTrace(tracePage)
    tracePending = tracePage.entries.length >= 128
  } catch (caught) {
    runtimeError.value = caught instanceof Error ? caught.message : String(caught)
  }
  if (!disposed && (ymodemStatus.value.active || ymodemCancelling.value || tracePending)) {
    ymodemTimer = setTimeout(pollYmodemStatus, 150)
  }
}

async function startYmodem(): Promise<void> {
  const file = ymodemFile.value
  if (!file || !transmitEnabled.value || ymodemStarting.value) return
  ymodemStarting.value = true
  runtimeError.value = ''
  ymodemTraceCursor = 0
  ymodemTraceTransferId = 0
  if (viewMode.value !== 'terminal') setViewMode('terminal')
  await nextTick()
  terminalPanel.value?.activate()
  terminalPanel.value?.write(tr(
    `\r\n[YMODEM] 准备发送 ${file.name}（${file.size} B）…\r\n`,
    `\r\n[YMODEM] Preparing ${file.name} (${file.size} B)…\r\n`,
  ))
  try {
    const status = await requestJson(
      `/api/dash/serial/ymodem/start?port=${encodeURIComponent(portName.value)}&filename=${encodeURIComponent(file.name)}`,
      { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file },
    )
    applyYmodemStatus(status)
    void pollYmodemStatus()
  } catch (caught) {
    runtimeError.value = caught instanceof Error ? caught.message : String(caught)
    terminalPanel.value?.write(tr(
      `\r\n[YMODEM] 启动失败：${runtimeError.value}\r\n`,
      `\r\n[YMODEM] Failed to start: ${runtimeError.value}\r\n`,
    ))
    toast.error(tr('YMODEM 启动失败：', 'Failed to start YMODEM: ') + runtimeError.value)
  } finally {
    ymodemStarting.value = false
  }
}

async function cancelYmodem(): Promise<void> {
  if (!ymodemActive.value || ymodemCancelling.value) return
  ymodemCancelling.value = true
  try {
    applyYmodemStatus(await requestJson('/api/dash/serial/ymodem/cancel', { method: 'POST' }))
    void pollYmodemStatus()
  } catch (caught) {
    ymodemCancelling.value = false
    runtimeError.value = caught instanceof Error ? caught.message : String(caught)
    toast.error(tr('取消 YMODEM 失败：', 'Failed to cancel YMODEM: ') + runtimeError.value)
  }
}

async function changeRecording(action: 'start' | 'stop', request?: SerialRecordingRequest): Promise<void> {
  if (recordingBusy.value) return
  recordingBusy.value = true
  recordingError.value = ''
  try {
    recording.value = await requestJson(`/api/dash/serial/recording/${action}`, {
      method: 'POST', ...(request ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request) } : {}),
    })
  } catch (caught) {
    recordingError.value = caught instanceof Error ? caught.message : String(caught)
  } finally {
    await refreshStatus()
    recordingBusy.value = false
  }
}
function startRecording(request: SerialRecordingRequest): Promise<void> { return changeRecording('start', request) }
function stopRecording(): Promise<void> { return changeRecording('stop') }

async function changeSequence(action: 'start' | 'stop', request: SerialSequenceRequest | {port: string}): Promise<void> {
  if (sequenceBusy.value) return
  sequenceBusy.value = true
  sequenceError.value = ''
  try {
    await requestJson(`/api/dash/serial/sequence/${action}`, { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request) })
  } catch (caught) {
    sequenceError.value = caught instanceof Error ? caught.message : String(caught)
  } finally {
    await refreshStatus()
    sequenceBusy.value = false
  }
}
function startSequence(request: SerialSequenceRequest): Promise<void> { return changeSequence('start', request) }
function stopSequence(port: string): Promise<void> { return changeSequence('stop', { port }) }

async function submitExtra(path: string, init: RequestInit, isFile: boolean): Promise<void> {
  if (extrasBusy.value) return
  extrasBusy.value = true; extrasError.value = ''; extrasNotice.value = ''; broadcastResults.value = null
  try {
    const result = await requestJson(path, init)
    if (isFile) extrasNotice.value = tr(`已提交 ${result.bytes} B，请查看命令队列状态。`, `Queued ${result.bytes} B; see command sequence status.`)
    else broadcastResults.value = result.results
  } catch (caught) { extrasError.value = caught instanceof Error ? caught.message : String(caught) }
  finally { await refreshStatus(); extrasBusy.value = false }
}
function broadcast(request: {data: string; hex: boolean}): Promise<void> {
  return submitExtra('/api/dash/serial/broadcast', {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(request)}, false)
}
function sendRawFile(file: File, hex: boolean, port: string): Promise<void> {
  return submitExtra(`/api/dash/serial/file/upload?port=${encodeURIComponent(port)}&hex=${hex}`, {method:'POST', headers:{'Content-Type':'application/octet-stream'}, body:file}, true)
}

async function refreshStatus(): Promise<void> {
  try {
    applyStatus(await requestJson('/api/dash/serial/status'))
  } catch { /* retry on the next low-rate poll */ }
}

async function pollStatus(): Promise<void> {
  await refreshStatus()
  if (!disposed) statusTimer = setTimeout(pollStatus, IS_REMOTE && !running.value ? 4000 : 1000)
}

async function doStart(): Promise<void> {
  if (!portName.value || validBaudrate.value === null || starting.value || readingBaudrates.value) return
  starting.value = true
  runtimeError.value = ''
  try {
    const result = await requestJson('/api/dash/serial/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(automation.value.profile || automation.value.rules.length ? {
          profile: automation.value.profile, auto_reply_rules: automation.value.rules,
        } : {}),
        ports: [{
          port: portName.value,
          baudrate: validBaudrate.value,
          databits: databits.value,
          stopbits: stopbits.value,
          parity: parity.value,
        }],
      }),
    })
    if (result?.status !== 'already_running') {
      logBinary.reset()
      terminalBinary.reset()
      logPanel.value?.clear()
      terminalPanel.value?.clear()
      stats.value = { rx_count: 0, tx_count: 0, rx_bytes: 0, tx_bytes: 0, bytes_per_sec: 0 }
    }
    running.value = true
    portStatuses.value = { [portName.value]: 'opening' }
    syncBinaryStream()
    await refreshStatus()
    toast.success(tr('串口助手已启动', 'Serial Assistant started'))
  } catch (caught) {
    runtimeError.value = caught instanceof Error ? caught.message : String(caught)
    toast.error(tr('启动失败：', 'Start failed: ') + runtimeError.value)
  } finally {
    starting.value = false
  }
}

async function doStop(): Promise<void> {
  if (!running.value || stopping.value) return
  stopping.value = true
  runtimeError.value = ''
  try {
    await requestJson('/api/dash/serial/stop', { method: 'POST' })
    running.value = false
    portStatuses.value = {}
    toast.info(tr('串口助手已停止', 'Serial Assistant stopped'))
  } catch (caught) {
    runtimeError.value = caught instanceof Error ? caught.message : String(caught)
    toast.error(tr('停止失败：', 'Stop failed: ') + runtimeError.value)
  } finally {
    stopping.value = false
  }
}

function syncBinaryStream(): void {
  if (replaying.value) return
  // Subscribe while idle as well: API-started sessions may emit their entire
  // first response before the next status poll. This never opens the UART.
  if (attachedMode === viewMode.value) return
  if (attachedMode === 'log') logBinary.stop()
  else if (attachedMode === 'terminal') terminalBinary.stop()
  if (viewMode.value === 'log') logBinary.start()
  else terminalBinary.start()
  attachedMode = viewMode.value
}

function detachBinaryStreams(): void {
  logBinary.stop()
  terminalBinary.stop()
  attachedMode = null
}

function acceptSerialSource(source: { port: string; session: string }): boolean {
  if (replaying.value || source.port !== portName.value) return false
  const key = `${source.session}:${source.port}`
  if (displayedSource !== key) {
    displayedSource = key
    logPanel.value?.clear()
    terminalPanel.value?.clear()
  }
  return true
}

watch(() => terminalBinary.serialTerminal.value, chunk => {
  if (viewMode.value === 'terminal' && chunk?.text && acceptSerialSource(chunk)) terminalPanel.value?.write(chunk.text)
})

watch(() => logBinary.serialLines.value, batch => {
  if (viewMode.value !== 'log' || !batch || !acceptSerialSource(batch)) return
  logPanel.value?.append(batch.lines.map(line => ({
    time: line.timestampNs,
    level: line.direction === 'RX' ? 'data' : 'warning',
    label: line.direction,
    text: visibleAscii(line.ascii.replace(/[\r\n]/g, '')),
    continuesPrevious: line.continuesPrevious,
    raw: hexToBytes(line.rawHex),
  } satisfies VirtualLogInput)))
})

watch([() => logBinary.error.value, () => terminalBinary.error.value], ([logError, terminalError]) => {
  const activeError = viewMode.value === 'log' ? logError : terminalError
  if (activeError) runtimeError.value = activeError
})

async function sendSerial(payload: Uint8Array): Promise<void> {
  if (!transmitEnabled.value) throw new Error(tr('串口尚未打开', 'Serial port is not open'))
  await requestJson('/api/dash/serial/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ port: portName.value, data: toHexPayload(payload), hex: true }),
  })
}

function persistTransmitSettings(next: DesktopSettings): void {
  serialSettings.value = saveSerialAssistantSettings(serialStorage, {
    transmitMode: next.transmitMode,
    lineEnding: next.lineEnding,
    sendHistory: next.sendHistory,
  })
}

function setViewMode(mode: 'log' | 'terminal'): void {
  if (viewMode.value === mode) return
  viewMode.value = mode
  syncBinaryStream()
  if (replaying.value) void nextTick(() => trafficControls.value?.redraw())
  if (mode === 'terminal') void nextTick(() => terminalPanel.value?.activate())
}

function queueTerminalInput(data: string): void {
  if (!transmitEnabled.value || !data) return
  terminalInput += data
  if (terminalInputTimer === null) terminalInputTimer = setTimeout(flushTerminalInput, 8)
}

function flushTerminalInput(): void {
  terminalInputTimer = null
  if (!terminalInput) return
  const payload = terminalEncoder.encode(terminalInput)
  terminalInput = ''
  terminalSendChain = terminalSendChain
    .then(() => sendSerial(payload))
    .then(() => { runtimeError.value = '' })
    .catch(caught => { runtimeError.value = caught instanceof Error ? caught.message : String(caught) })
}

function clearVisibleOutput(): void {
  if (viewMode.value === 'terminal') terminalPanel.value?.clear()
  else logPanel.value?.clear()
}


function hexToBytes(value: string): Uint8Array {
  const compact = value.replace(/\s+/g, '')
  const bytes = new Uint8Array(compact.length / 2)
  for (let index = 0; index < bytes.length; index += 1) {
    bytes[index] = Number.parseInt(compact.slice(index * 2, index * 2 + 2), 16)
  }
  return bytes
}

function visibleAscii(value: string): string {
  return value.replace(/\r/g, '\\r').replace(/\n/g, '\\n')
}

onMounted(async () => {
  syncBinaryStream()
  await refreshPorts()
  await refreshStatus()
  void pollStatus()
})

onUnmounted(() => {
  disposed = true
  detachBinaryStreams()
  if (statusTimer !== null) clearTimeout(statusTimer)
  if (ymodemTimer !== null) clearTimeout(ymodemTimer)
  if (terminalInputTimer !== null) clearTimeout(terminalInputTimer)
  terminalInput = ''
})
// Restoring a layout never opens a port, resumes transmission or loads a file.
defineExpose({
  catalog: () => [],
  read: () => ({ running: running.value, replaying: replaying.value, view: { mode: viewMode.value, format: logDisplayMode.value, timestamps: showLogTimestamp.value, extensions: extensionsOpen.value } }),
  restore: (view: Record<string, unknown>) => {
    if (view.mode === 'log' || view.mode === 'terminal') viewMode.value = view.mode
    if (view.format === 'text' || view.format === 'hex') logDisplayMode.value = view.format
    if (typeof view.timestamps === 'boolean') showLogTimestamp.value = view.timestamps
    if (typeof view.extensions === 'boolean') extensionsOpen.value = view.extensions
  },
})
</script>

<style scoped>
.serial-assistant { container: serial / inline-size; display: flex; flex: 1 1 auto; min-width: 0; min-height: 0; flex-direction: column; overflow-y: auto; }
.serial-config-row { display: flex; flex-wrap: wrap; align-items: end; gap: 7px; }
.serial-config-row label { display: grid; gap: 3px; color: var(--muted); font-size: 11px; }
.serial-config-row select, .serial-config-row input { height: 30px; min-width: 64px; max-width: 220px; box-sizing: border-box; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); color: inherit; }
.serial-config-row input { width: 90px; }
.serial-config-row label:first-child select { width: 180px; }
.serial-extensions-toggle { display: inline-flex; align-items: center; gap: 6px; margin-left: auto; min-height: 30px; padding: 4px 9px; border: 1px solid var(--border); border-radius: 5px; background: transparent; color: var(--muted); cursor: pointer; font-size: 12px; }
.serial-extensions-toggle:hover, .serial-extensions-toggle.active { color: var(--accent); border-color: var(--accent); }
.serial-extensions-toggle .rotated { transform: rotate(180deg); }
.extensions-status { color: var(--accent); }
.serial-extensions { flex: 0 0 auto; margin-top: 8px; }
.serial-toolbar { display: flex; min-width: 0; align-items: center; gap: 10px; margin-top: 8px; }
.serial-file-tools { display: contents; }
.ymodem-bar { display: grid; grid-template-columns:auto auto auto minmax(120px,1fr) auto auto; align-items:center; gap:7px; margin-top:8px; padding:7px 8px; border:1px solid var(--border); border-radius:var(--radius); background:var(--surface); font-size:11px; }
.ymodem-bar strong { color:var(--accent); letter-spacing:.04em; }
.ymodem-file-button { position:relative; overflow:hidden; padding:5px 8px; border:1px solid var(--border); border-radius:4px; cursor:pointer; white-space:nowrap; }
.ymodem-file-button input { position:absolute; inset:0; width:100%; height:100%; opacity:0; cursor:pointer; }
.ymodem-file-button.disabled { opacity:.45; cursor:not-allowed; }
.ymodem-file-name { min-width:0; overflow:hidden; color:var(--muted); text-overflow:ellipsis; white-space:nowrap; }
.ymodem-bar progress { width:90px; }
.ymodem-progress { color:var(--muted); font-family:var(--font-mono); white-space:nowrap; }
.view-mode-switch { display: inline-flex; flex: 0 0 auto; overflow: hidden; border: 1px solid var(--border); border-radius: 4px; }
.view-mode-switch button { display: inline-flex; height: 26px; align-items: center; gap: 5px; padding: 0 8px; border: 0; background: var(--surface); color: var(--muted); cursor: pointer; }
.view-mode-switch button + button { border-left: 1px solid var(--border); }
.view-mode-switch button.active { background: var(--accent); color: #fff; }
.serial-metrics { overflow-wrap: anywhere; display: flex; min-width: 0; flex: 1 1 auto; flex-wrap: wrap; gap: 0; color: var(--muted); font-family: var(--font-mono); font-size: 11px; }
.serial-metrics span + span::before { margin: 0 6px; color: var(--dim); content: '\00b7'; }
.runtime-error, .status-error { color: var(--danger); }
.runtime-error { margin-top: 6px; font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; user-select: text; }
.icon-action { display: inline-grid; width: 30px; height: 30px; place-items: center; padding: 0; border: 1px solid var(--border); border-radius: 4px; background: var(--surface); color: var(--muted); cursor: pointer; }
.clear-action { width: 26px; height: 26px; margin-left: auto; }
.icon-action:hover { border-color: var(--accent); color: var(--accent); }
.spinning { animation: spin 0.8s linear infinite; }
.serial-log { margin-top: 8px; border: 1px solid var(--border); border-radius: var(--radius); }
.serial-terminal-shell { display: flex; overflow: hidden; }
.serial-log, .serial-terminal-shell {
  flex: 1 1 0;
  min-height: clamp(80px, calc(var(--app-height, 100dvh) - 485px), 260px);
}
.serial-terminal-shell :deep(.rtt-terminal-panel) { width: 100%; min-height: 0; }
.ymodem-file-button:focus-within { outline: 2px solid var(--accent); outline-offset: -2px; }
.serial-assistant :deep(.rtt-transmit-wrapper) { margin-top: 8px; }
@keyframes spin { to { transform: rotate(360deg); } }
@container serial (max-width: 800px) {
  .serial-terminal-shell :deep(.rtt-terminal-panel) { margin-top: 4px; }
  .serial-config-row :is(.btn, .serial-extensions-toggle), .ymodem-bar .btn { padding: 4px 8px; min-height: 30px; }
  .serial-config-row { gap: 4px 6px; }
  .serial-config-row label:first-child { min-width: 0; }
  .serial-config-row:has(.baud-read) label:first-child { flex: 1 1 max(148px, 100% - 280px); }
  .serial-config-row label:first-child select { width: 100%; max-width: none; }
  .serial-toolbar { gap: 6px; margin-top: 4px; flex-wrap: wrap; }
  .serial-metrics { flex-basis: 220px; line-height: 1.3; }
  .serial-file-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
  .serial-file-tools :deep(.traffic-log-controls:has(.replay-controls)) { flex-basis: 100%; }
  .ymodem-bar { flex: 1 1 300px; display: flex; flex-wrap: wrap; padding: 3px 6px; margin-top: 4px; }
  .ymodem-file-name { flex: 1 1 94px; }
  .ymodem-progress { white-space: normal; overflow-wrap: anywhere; }
  .serial-assistant :deep(.traffic-log-controls) { margin: 0; }
  .serial-assistant :deep(.rtt-transmit-wrapper) { margin-top: 4px; }
}
@container serial (max-width: 525px) {
  .serial-config-row label:first-child { flex: 1 1 180px; }
  .serial-toolbar { align-items: flex-start; }
  .serial-file-tools :deep(.traffic-log-controls) { margin-left: auto; }
  .serial-metrics { order: 3; flex-basis: 100%; }
  .serial-assistant :deep(.rtt-transmit-bar) { grid-template-columns: 42px 20px minmax(70px, 1fr) 32px 32px 58px 34px; }
  .serial-assistant :deep(.send-button span) { display: none; }
  .serial-assistant :deep(.send-button) { width: 34px; padding: 0; }
}

@container serial (max-width: 360px) {
  .serial-assistant :deep(.rtt-transmit-bar) {
    grid-template-columns: 42px minmax(0, 1fr) 32px 32px 58px 34px;
    padding-inline: 4px;
  }
  .serial-assistant :deep(.direction-icon) { display: none; }
  .serial-assistant :deep(.history-menu) { max-width: calc(100cqw - 120px); }
}

</style>
