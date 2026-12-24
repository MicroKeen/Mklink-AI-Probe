<script setup lang="ts">
import { hpmGeometryKnown, ispUuidSupported } from '../lib/hpmFlashConfig'
import { displayError, requestError } from '../lib/requestError'
import { frontendFetch as fetch } from '../lib/frontendControl'

import { useGuiId } from '../lib/guiAutomation'
const guiId = useGuiId()
import HpmFlashConfigPanel from "../components/HpmFlashConfigPanel.vue"
import { useHpmFlashConfig } from "../composables/useHpmFlashConfig"
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue'
import { consumerTarget, saveConsumerTarget, TARGET_SELECTION_CHANGED, PACKS_CHANGED } from '../lib/targetSelection'
import { selectDownloadProbe } from '../lib/downloadProbe'
import { hpmJtagOtpProfile, hpmOtpProfile } from '../lib/hpmOtpProfiles'
import { hpmIspOutput, hpmIspConnection, type IspConnection } from '../lib/hpmIspOutput'
import ConfirmationDialog from '../components/ConfirmationDialog.vue'
import WorkVolumePanel from '../components/WorkVolumePanel.vue'
import OfflinePackageCounter from '../components/OfflinePackageCounter.vue'
import DeviceConfigurationPanel from '../components/DeviceConfigurationPanel.vue'
import HpmOfflineOtpPanel from '../components/HpmOfflineOtpPanel.vue'
import HpmIspSettings from '../components/HpmIspSettings.vue'
import HpmIspOtpPanel from '../components/HpmIspOtpPanel.vue'
import type { HpmIspOtpChange, HpmIspOtpBatchPlan, HpmIspOtpSnapshot } from '../types/hpmOtp'
import { API_BASE, IS_REMOTE } from '../lib/runtimeEndpoint'
import { saveBlobFile, saveBlobFileName } from '../lib/downloadTextFile'
import { flashClocks, formatFlashClock } from '../lib/flashClocks'
import type { OfflineSerialNumber, HpmOfflineOtp, HpmIspConfig, HpmIspOfflineOtp } from '../types/offlineFlash'
import { HPM_ISP_BAUD_RATES } from '../types/offlineFlash'
import { provideConfirmation } from '../composables/useConfirmation'
import { OfflineFlashApiError, useOfflineFlashApi } from '../composables/useOfflineFlashApi'
import { useOnlineFlashApi } from '../composables/useOnlineFlashApi'
import { tr } from '../composables/useLanguage'
import { listenForFirmwarePathDrops, pickFirmwareFiles, pickFlmFiles } from '../lib/filePicker'
import type { TargetRecord } from '../types/onlineFlash'
import type {
  OfflineAlgorithmCandidate,
  OfflineAlgorithmConfig,
  OfflineConfigPayload,
  OfflineDeployResult,
  OfflineDiskStatus,
  OfflineFirmwareConfig,
  OfflineSecurityCapability,
} from '../types/offlineFlash'

interface AlgorithmRow extends Omit<OfflineAlgorithmCandidate, 'source_kind'> {
  source_kind: 'upload' | 'pack' | 'profile' | 'existing'
  file: File | null
  source_path: string | null
}

interface FirmwareRow {
  id: string
  file: File | null
  source_path: string | null
  original_name?: string
  source_stamp: string
  file_name: string
  format: 'bin' | 'hex' | 'elf' | 'axf'
  base_address: string
  algorithm_id: string
  matchedIds?: string[]
  manualSelection?: boolean
  manualBase?: boolean
}

type ProbeModel = 'V2' | 'V3' | 'V4'
defineOptions({ name: 'OfflineFlashView' })

const OFFLINE_STORAGE_KEY = 'mklink.offlineFlash.settings'
function savedSettings(): { model?: ProbeModel; scriptName?: string; packageDirectory?: string; idcodeTimeout?: number; swdClock?: number; jtagClock?: number; ispBaudRate?: number; verifyAfterDownload?: boolean } {
  if (IS_REMOTE) return {}
  try { return JSON.parse(localStorage.getItem(OFFLINE_STORAGE_KEY) || '{}') } catch { return {} }
}
const saved = savedSettings()
function validIspBaud(value: unknown): value is number {
  return typeof value === 'number' && HPM_ISP_BAUD_RATES.some(rate => rate === value)
}
let savedIspBaud = validIspBaud(saved.ispBaudRate) ? saved.ispBaudRate : 2000000

function isHpmPart(partNumber: string): boolean {
  return partNumber.trim().toLowerCase().startsWith('hpm')
}


const offline = useOfflineFlashApi()
const online = useOnlineFlashApi()
const { message: confirmationMessage, confirm: confirmRisk, answer: answerConfirmation } = provideConfirmation()

const disk = ref<OfflineDiskStatus | null>(null)
const probePresent = computed(() => !!(disk.value?.available || disk.value?.probe_id || disk.value?.probes?.length))
const diskProbe = ref('')
const diskLoading = ref(false)
const diskStatusFailed = ref(false)
let diskRequestInFlight = false
let diskForceRefreshPending = false
let requestedDiskProbe = ''
let diskPollTimer: ReturnType<typeof setTimeout> | null = null
let diskPollingEnabled = false
let diskPollGeneration = 0
let diskRequestRevision = 0
const model = ref<ProbeModel | ''>(saved.model ?? '')
const scriptName = ref(saved.scriptName ?? 'factory-download.py')
const automaticCount = ref(1)
const idcodeTimeout = ref(saved.idcodeTimeout ?? 10000)
const swdClock = ref(saved.swdClock ?? 10000000)
const jtagClock = ref(saved.jtagClock ?? 0)
const clockBus = computed(() => hpmMode.value ? 'JTAG' : 'SWD')
const offlineClocks = computed(() => flashClocks(disk.value?.flash_clocks_hz, clockBus.value, true))

const algorithms = ref<AlgorithmRow[]>([])
const firmwares = ref<FirmwareRow[]>([])
const targetQuery = ref(consumerTarget('offline') || 'STM32F103RC')
const targetPart = ref('')
const { words: hpmWords, flashCfg: hpmFlashCfg, referenceBoard: hpmReferenceBoard, storageError: hpmStorageError, setWords: setHpmWords } = useHpmFlashConfig(targetPart)
const programmingProtocol = ref<'debug' | 'hpm_rom_isp_uart'>('debug')
const beepOnCompletion = ref(true)
const beepDurationMs = ref(1000)
const resetAfterDownload = ref(true)
const verifyAfterDownload = ref(saved.verifyAfterDownload !== false)
const resetMode = ref<'software' | 'hardware' | 'power_cycle'>('software')
const resetVoltageMv = ref(3300)
const ispConnection = ref<IspConnection>('idle')
const ispConfig = ref<HpmIspConfig>({
  baud_rate: savedIspBaud, connect_timeout_ms: 30000, command_timeout_ms: 10000,
  memory_id: '0x10000', config_address: '0x200',
  nor_options: ['0xFCF90002', '0x6', '0x1000'],
  flash_base: '0x80000000', sector_size: 4096,
  rearm_mode: 'isp_reconnect',
  completion: { beep: true, beep_duration_ms: 1500, reset: 'none', restore_voltage_mv: null, power_off_ms: 200 },
})
const securityCapability = ref<OfflineSecurityCapability | null>(null)
const securityLoading = ref(false)
const eraseAllBeforeDownload = ref(false)
const unlockBeforeDownload = ref(false)
const lockAfterDownload = ref(false)
const securityVoltageMv = ref(3300)
const targets = ref<TargetRecord[]>([])
const targetBusy = ref(false)
const targetSearchBox = ref<HTMLElement | null>(null)
const targetSuggestionsOpen = ref(false)
const activeTargetSuggestion = ref(-1)
const flashBusy = ref(false)
const workVolumeBusy = ref(false)
const operationBusy = computed({
  get: () => flashBusy.value || workVolumeBusy.value,
  set: (value: boolean) => { flashBusy.value = value },
})
const workVolumeBlocked = ref(false)
const otpReading = ref(false)
const otpSnapshot = ref<HpmIspOtpSnapshot | null>(null)
const workspaceTab = ref<'image' | 'configuration'>('image')
const otpPlan = ref<HpmIspOtpBatchPlan | null>(null)
const otpResult = ref('')
const otpError = ref('')
const ispOfflineOtp = ref<HpmIspOfflineOtp>()
const ispOtpPending = ref(false)
function setIspOfflineOtp(config: HpmIspOfflineOtp | undefined, pending: boolean): void {
  ispOfflineOtp.value = config; ispOtpPending.value = pending
}
let otpRevision = 0
function clearOtpPlan(): void { otpPlan.value = null }
function invalidateOtp(): void { otpRevision++; otpSnapshot.value = null; otpError.value = ''; otpResult.value = ''; ispOfflineOtp.value = undefined; ispOtpPending.value = false; clearOtpPlan() }
watch([targetPart, model, programmingProtocol, diskProbe, () => disk.value?.probe_id], invalidateOtp)
const error = ref('')
const errorTitle = ref('')
const errorDetail = ref('')
const notice = ref('')
const deploymentRequestId = ref('')
const deploymentUncertain = ref(false)
const triggerLines = ref<string[]>([])
const triggerLog = ref<HTMLElement>()
let followOutput = true
function trackOutputPosition() {
  const log = triggerLog.value
  if (log) followOutput = log.scrollHeight - log.clientHeight - log.scrollTop < 8
}
const displayedTriggerLines = computed(() => ispMode.value && !deployedFormat.value ? hpmIspOutput(triggerLines.value) : triggerLines.value)

const triggerUncertain = ref(false)
const deployedScriptName = ref('')
const deployedModel = ref<'V2' | 'V3' | 'V4' | ''>('')
const firmwareDropActive = ref(false)
let sourcePollTimer: ReturnType<typeof setTimeout> | null = null
let sourcePollingEnabled = false
let stopNativeDropListener: (() => void) | null = null
let securityRequestSequence = 0
let targetSearchTimer: ReturnType<typeof setTimeout> | null = null

let sequence = 0
const nextId = (prefix: string) => `${prefix}-${++sequence}`

const effectiveModel = computed(() => model.value)
const packageFilename = computed(() => {
  const first = firmwares.value[0]
  const name = first?.original_name || first?.file_name
  return name ? name.replace(/\.(bin|hex|elf|axf)$/i, '.MKP') : 'MKLINK.MKP'
})
const folderOverride = ref(saved.packageDirectory ?? saved.scriptName?.replace(/\.py$/i, ''))
const packageDirectory = computed({
  get: () => folderOverride.value ?? (targetPart.value.replace(/[^A-Za-z0-9_-]/g, '') || 'MKLinkJob'),
  set: (name: string) => { folderOverride.value = name },
})
const automaticProgramming = ref(false)
const hpmMode = computed(() => isHpmPart(targetPart.value))
const checkedCapability = ref<{ probe_id: string; mkp_v1: boolean; hpm_v1?: boolean; counter_v1?: boolean; option_register_v1?: boolean; option_flash_regions_v1?: boolean; option_pair_reload_v1?: boolean; option_pair_rdp_v1?: boolean | null; option_feature_page1?: number | null; option_direct_word_v1?: boolean; option_control_v1?: boolean; option_power_cycle_v1?: boolean } | null>(null)
let probeSelectionRevision = 0
// The host compiler targets the latest file format for the selected model only
// after discovery reports no probe. These defaults never authorize device I/O.
const hostMode = computed(() => !!disk.value && !probePresent.value && !diskStatusFailed.value)
const hostNative = computed(() => hostMode.value && (model.value === 'V3' || model.value === 'V4'))
type CapabilityKey = Exclude<keyof NonNullable<typeof checkedCapability.value>, 'probe_id'>
function capability<K extends CapabilityKey>(key: K) {
  const cached = disk.value?.probe_id && disk.value.probe_id === checkedCapability.value?.probe_id
    ? checkedCapability.value : null
  return disk.value?.[key] ?? cached?.[key] ?? null
}
const currentPackageSupport = computed(() => hostNative.value ? true : capability('mkp_v1'))
const hpmSupport = computed(() => hostNative.value ? model.value === 'V4' : capability('hpm_v1'))
const armCounterSupport = computed(() => hostNative.value ? true : capability('counter_v1'))
const registerSupport = computed(() => hostNative.value ? true : capability('option_register_v1'))
const regionsSupport = computed(() => hostNative.value ? true : capability('option_flash_regions_v1'))
const pairSupport = computed(() => hostNative.value ? true : capability('option_pair_reload_v1'))
const pairRdpRequested = computed(() => securityCapability.value?.apply_method === 'option-pairs' && securityRequested.value)
const pairRdpSupport = computed(() => hostNative.value ? true : capability('option_pair_rdp_v1'))
const pairRequested = computed(() => pairRdpRequested.value || (securityCapability.value?.apply_method === 'option-pairs' && Object.keys(optionByteChanges.value).length > 0))
const directSupport = computed(() => hostNative.value ? true : capability('option_direct_word_v1'))
const userWordPage = computed(() => Object.keys(optionByteChanges.value).length ? securityCapability.value?.field_page1 ?? 0 : 0)
const featurePage = computed(() => hostNative.value ? (model.value === 'V4' ? 0x7fdff : 0x73e17) : capability('option_feature_page1'))
const ispCounterSupport = computed(() => featurePage.value == null ? null : !!(featurePage.value & 64))
const nativeClockAvailable = computed(() => !!(Number(featurePage.value) & 128))
const autoAvailable = computed(() => {
  if (effectiveModel.value === 'V3') return nativePackage.value && !!(Number(featurePage.value) & 0x10)
  if (!directoryJob.value) return false
  if (ispMode.value) return !ispOfflineOtp.value && !ispOtpPending.value && ispUuidSupported(targetPart.value)
    && ispCounterSupport.value === true
  return !hpmOfflineOtp.value && !!(Number(featurePage.value) & 16)
})
const userWordReady = computed(() => (Number(featurePage.value) & userWordPage.value) === userWordPage.value)
const directRequested = computed(() => userWordPage.value > 0 || securityRequested.value && securityCapability.value?.apply_method === 'direct-word')
const controlSupport = computed(() => hostNative.value ? true : capability('option_control_v1'))
const powerCycleSupport = computed(() => hostNative.value ? true : capability('option_power_cycle_v1'))
const trackOverride = ref<boolean | null>(null)
const maxSuccessCount = ref<number | ''>(0)
const issuerCredential = ref<File | null>(null)
const issuerError = ref('')
const savingCredential = ref(false)
async function createIssuerCredential() {
  savingCredential.value = true
  try {
    const key = new File([crypto.getRandomValues(new Uint8Array(32))], 'MKLink-issuer.mkkey', { type: 'application/octet-stream' })
    const name = await saveBlobFileName(key.name, key)
    if (name) {
      issuerCredential.value = new File([key], name, { type: key.type })
      issuerError.value = ''
    }
  } catch (error) { setError(error) }
  finally { savingCredential.value = false }
}
function selectIssuerCredential(event: Event) {
  const input = event.target as HTMLInputElement
  const key = input.files?.[0]
  input.value = ''
  if (!key) return
  if (key.size !== 32) {
    issuerCredential.value = null
    issuerError.value = tr('请选择制包方保存的 32 字节凭据文件。', 'Select the 32-byte issuer credential file.')
    return
  }
  issuerError.value = ''
  issuerCredential.value = key
}
const currentFormatSupport = computed(() => hpmMode.value ? hpmSupport.value : currentPackageSupport.value)
const packageModel = computed(() => effectiveModel.value === 'V3' || effectiveModel.value === 'V4')
const taskFormat = computed(() => {
  const supported = currentFormatSupport.value
  if (!supported) return 'script'
  if (!hpmMode.value) return 'mkp_v1'
  return effectiveModel.value === 'V4' ? 'hpm_v1' : 'script'
})
const nativePackage = computed(() => packageModel.value && taskFormat.value === 'mkp_v1')
const hpmCounterSupport = computed(() => featurePage.value == null ? null : !!(featurePage.value & 32))
const counterSupport = computed(() => ispMode.value ? ispCounterSupport.value : hpmMode.value ? hpmCounterSupport.value : armCounterSupport.value)
const counterEligible = computed(() => (nativePackage.value && !hpmMode.value)
  || (nativeHpmJob.value && !hpmOfflineOtp.value && !ispOfflineOtp.value && !ispOtpPending.value
    && counterSupport.value === true))
const effectiveAuto = computed(() => automaticProgramming.value && autoAvailable.value)
// A host-only selection must not silently turn into a finite batch when a
// connected V3 reports older firmware. Allow the user to clear the selection.
const autoBlocked = computed(() => effectiveModel.value === 'V3' && automaticProgramming.value && !autoAvailable.value)
const trackPackage = computed({
  get() {
    if (trackOverride.value === true && Number(maxSuccessCount.value) > 0) return true
    if (!counterEligible.value || counterSupport.value === false) return false
    if (ispMode.value && effectiveAuto.value) return true
    return trackOverride.value ?? true
  },
  set(enabled: boolean) { trackOverride.value = enabled },
})
const selectedJtagClock = computed(() => nativeHpmJob.value && !ispMode.value && nativeClockAvailable.value ? jtagClock.value : 0)
const validCount = computed(() => !trackPackage.value || (typeof maxSuccessCount.value === 'number'
  && Number.isInteger(maxSuccessCount.value) && maxSuccessCount.value >= 0 && maxSuccessCount.value <= 999999))
const nativeHpmJob = computed(() => effectiveModel.value === 'V4' && taskFormat.value === 'hpm_v1')
const finiteQuota = computed(() => trackPackage.value && Number(maxSuccessCount.value) > 0)
const protectedBatch = computed(() => finiteQuota.value && !!issuerCredential.value)
const newBatchSupported = computed(() => !!(Number(featurePage.value) & 0x10000))
const serialEnabled = ref(false)
const serial = ref<OfflineSerialNumber>({ address: '', encoding: 'binary_le', width: 4, start: 1, step: 1 })
const hpmImageMode = computed(() => nativeHpmJob.value && !hpmOfflineOtp.value && !hpmOtpPending.value
  && !ispOfflineOtp.value && !ispOtpPending.value)
const hpmBinary = computed(() => hpmImageMode.value && (protectedBatch.value || serialEnabled.value))
const hpmTransportSupport = computed(() => !!(Number(featurePage.value) & (ispMode.value ? 0x8000 : 0x4000)))
const serialMode = computed(() => (nativePackage.value && !hpmMode.value && !ispMode.value) || hpmImageMode.value)
const useCounter = computed(() => trackPackage.value && (counterSupport.value !== false || protectedBatch.value || serialEnabled.value))
const norSize = ref<number | ''>('')
const norSector = ref<number | ''>('')
const customGeometry = computed(() => hpmBinary.value && !ispMode.value && !hpmGeometryKnown(hpmReferenceBoard.value || ''))
watch(targetPart, () => { norSize.value = ''; norSector.value = '' })
const serialSupported = computed(() => hpmMode.value ? hpmTransportSupport.value : armCounterSupport.value === true && !!(Number(featurePage.value) & 0x2000))
const serialError = computed(() => {
  if (!serialEnabled.value) return ''
  const { address, encoding, width, start, step } = serial.value
  if (!/^0x[0-9a-f]{1,8}$/i.test(address) || Number(address) + width > 0x100000000)
    return tr('请输入有效的 Flash 地址，例如 0x08001000。', 'Enter a Flash address such as 0x08001000.')
  const binary = encoding.startsWith('binary')
  if (!Number.isInteger(width) || width < 1 || width > (binary ? 4 : 32))
    return tr('二进制宽度为 1–4 字节，ASCII 宽度为 1–32 字节。', 'Use 1–4 bytes for binary or 1–32 bytes for ASCII.')
  if (!Number.isInteger(start) || start < 0 || !Number.isInteger(step) || step < 1 || step > 0xffffffff)
    return tr('起始值须为非负整数，步长须为正的 32 位整数。', 'Use a nonnegative integer start and a positive 32-bit integer step.')
  const radix = binary ? 256 : encoding === 'ascii_decimal' ? 10 : 16
  const largest = Math.min(0xffffffff, radix ** width - 1)
  if (start > largest || (protectedBatch.value && Number(maxSuccessCount.value) - 1 > Math.floor((largest - start) / step)))
    return tr('序列号超出所选宽度或 32 位范围。', 'The serial number exceeds the selected width or the 32-bit range.')
  return ''
})
watch(serialEnabled, enabled => {
  if (enabled) {
    verifyAfterDownload.value = true
    if (disk.value?.available && featurePage.value == null) void checkPackageCapability()
  }
})
const secureQuotaCapable = computed(() => (nativePackage.value || (hpmImageMode.value && hpmTransportSupport.value))
  && !!(Number(featurePage.value) & 0x400))
const quotaStagingSupported = computed(() => !!(Number(featurePage.value) & 0x800))
const localIssuer = computed(() => !IS_REMOTE && ['127.0.0.1', 'localhost', '[::1]'].includes(new URL(API_BASE || '.', window.location.href).hostname))
const directoryJob = computed(() => nativeHpmJob.value || (effectiveModel.value === 'V4' && nativePackage.value))
const folderError = computed(() => {
  if (!directoryJob.value) return ''
  const name = packageDirectory.value
  if (!/^[A-Za-z0-9_., %&()=\[\]{}-]+$/.test(name) || /^[. ]|[. ]$/.test(name) || /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]) *(?:\.|$)/i.test(name)) {
    return tr('请输入下载器屏幕可显示的英文目录名。首尾不能是空格或点。', 'Use a screen-compatible ASCII folder name without leading or trailing dots or spaces.')
  }
  const filename = packageFilename.value
  if (!/^[A-Za-z0-9_., %&()=[\]{}-]+\.MKP$/.test(filename) || /^[. ]/.test(filename)
      || /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]) *(?:\.|$)/i.test(filename)) {
    return tr('请重命名第一个固件文件，使用下载器屏幕可显示的英文文件名。', 'Rename the first firmware file using a screen-compatible ASCII filename.')
  }
  const names = nativeHpmJob.value ? [packageFilename.value, ...firmwares.value.map(f =>
    useCounter.value ? 'I' + '0'.repeat(24) + '.' + f.format : f.file_name)] : [packageFilename.value]
  return names.some(file => name.length + file.length + 2 > 63)
    ? tr('目录和文件组成的完整路径最多为 63 字节。', 'The complete path is limited to 63 bytes.') : ''
})
const needsHpmFilenameUpdate = computed(() => nativeHpmJob.value && disk.value?.available && featurePage.value != null && !(featurePage.value & 256))
const deployedFormat = ref<'mkp_v1' | 'hpm_v1'>()
const deployedPackageCrc = ref<number>()
const connectUnderReset = ref(false)
const effectiveScriptName = computed(() => (
  directoryJob.value ? packageDirectory.value + '/' + packageFilename.value :
  nativePackage.value ? 'MKLINK.MKP' :
  effectiveModel.value === 'V2' || effectiveModel.value === 'V3'
    ? 'offline_download.py'
    : scriptName.value
))
const ispMode = computed(() => hpmMode.value && programmingProtocol.value === 'hpm_rom_isp_uart')
watch(() => [displayedTriggerLines.value.length, displayedTriggerLines.value.at(-1)], () => {
  if (!displayedTriggerLines.value.length) followOutput = true
  if (followOutput && triggerLog.value) triggerLog.value.scrollTop = triggerLog.value.scrollHeight
}, { flush: 'post' })
watch([targetPart, model], () => {
  if (!hpmMode.value || model.value !== 'V4') programmingProtocol.value = 'debug'
  if (hpmMode.value) resetAfterDownload.value = true
})
watch(model, () => { automaticProgramming.value = false })
watch(programmingProtocol, () => {
  hpmOfflineOtp.value = undefined
  automaticProgramming.value = false
  if (ispMode.value) {
    automaticCount.value = 1
    eraseAllBeforeDownload.value = false
    unlockBeforeDownload.value = false
    lockAfterDownload.value = false
    optionByteChanges.value = {}
  }
})
const selectedAlgorithmIds = computed(() => new Set(
  firmwares.value.flatMap(item => item.algorithm_id === '@address' ? item.matchedIds || [] : [item.algorithm_id]).filter(Boolean),
))
const selectedAlgorithms = computed(() => algorithms.value.filter(item => selectedAlgorithmIds.value.has(item.id)))
const unavailableSelectedAlgorithms = computed(() => selectedAlgorithms.value.filter(item => (
  item.source_kind === 'upload' ? !(item.file || item.source_path) : !item.available
)))
const selectionWarning = computed(() => unavailableSelectedAlgorithms.value.length
  ? tr(
    `烧录顺序使用的下载算法不可用：${unavailableSelectedAlgorithms.value.map(item => item.file_name).join('、')}。请在固件镜像中选择可用算法，或点击“添加本地 FLM”后选择该文件。`,
    `The flash sequence uses unavailable algorithms: ${unavailableSelectedAlgorithms.value.map(item => item.file_name).join(', ')}. Select an available algorithm for the image, or add and select a local FLM.`,
  )
  : '')
const optionByteChanges = ref<Record<string, number | string>>({})
const hpmOfflineOtp = ref<HpmOfflineOtp>()
const hpmOtpPending = ref(false)
function setHpmOfflineOtp(value: HpmOfflineOtp | undefined, pending: boolean) {
  hpmOfflineOtp.value = value; hpmOtpPending.value = pending
}
watch([targetPart, model, diskProbe, programmingProtocol], () => setHpmOfflineOtp(undefined, false))
const securityRequested = computed(() => unlockBeforeDownload.value || lockAfterDownload.value)
const registerRecipe = computed(() => securityCapability.value?.apply_method === 'register-v2')
const registerRequested = computed(() => registerRecipe.value && (securityRequested.value || Object.keys(optionByteChanges.value).length > 0))
const controlRequested = computed(() => nativePackage.value && (
  (securityRequested.value && securityCapability.value?.apply_method === 'register-v3')
  || Object.keys(optionByteChanges.value).some(name => name === 'nRST_STOP' || name === 'nRST_STDBY')
    && (securityCapability.value?.apply_method === 'register-v3' || securityCapability.value?.required_capability === 'OPTION_POWER_CYCLE_V1=1')
))
const needsPowerCycleFeature = computed(() => securityRequested.value && securityCapability.value?.required_capability === 'OPTION_POWER_CYCLE_V1=1')
const securityReady = computed(() => (
  !securityRequested.value
  || (
    !!securityCapability.value?.supported
    && (registerRecipe.value || securityCapability.value.apply_method === 'ctrl-ap'
      || securityCapability.value.voltage_options_mv.includes(securityVoltageMv.value))
  )
))
const canBuild = computed(() => (
  !!effectiveModel.value
  && (nativeHpmJob.value || ispMode.value || offlineClocks.value.includes(swdClock.value))
  && (directoryJob.value || nativePackage.value || !!disk.value?.available || (hostMode.value && model.value === 'V2' && !hpmMode.value))
  && (!selectedJtagClock.value || offlineClocks.value.includes(selectedJtagClock.value))
  && (!customGeometry.value || (Number(norSize.value) > 0 && Number(norSector.value) > 0))
  && validCount.value && !folderError.value && !serialError.value && !autoBlocked.value
  && (!serialEnabled.value || (serialMode.value && verifyAfterDownload.value && firmwares.value.length > 0))
  && (!finiteQuota.value || (!issuerError.value && firmwares.value.length > 0))
  && !(protectedBatch.value && workVolumeBlocked.value)
  && (!protectedBatch.value || (localIssuer.value && secureQuotaCapable.value && quotaStagingSupported.value && newBatchSupported.value))
  && securityReady.value && (!lockAfterDownload.value || verifyAfterDownload.value)
  && (!ispMode.value || !ispOtpPending.value || !!ispOfflineOtp.value)
  && (ispMode.value || !hpmOtpPending.value || !!hpmOfflineOtp.value)
  && ((firmwares.value.length === 0 && Object.keys(optionByteChanges.value).length > 0
    && !securityRequested.value && !eraseAllBeforeDownload.value)
  || (securityCapability.value?.standalone_unlock && unlockBeforeDownload.value && !lockAfterDownload.value && !eraseAllBeforeDownload.value
    && firmwares.value.length === 0 && Object.keys(optionByteChanges.value).length === 0)
  || (firmwares.value.length > 0 && (hpmMode.value
    ? (ispMode.value ? effectiveModel.value === 'V4' && validIspBaud(ispConfig.value.baud_rate)
        && firmwares.value.length <= 8 && firmwares.value.every(item => item.format === 'bin')
        && (ispConfig.value.completion.reset !== 'power_cycle' || !!ispConfig.value.completion.restore_voltage_mv)
      : !!hpmFlashCfg.value) && firmwares.value.every(item => (item.file || item.source_path) && (item.format !== 'bin' || !!item.base_address))
    : selectedAlgorithms.value.length > 0
      && unavailableSelectedAlgorithms.value.length === 0
      && firmwares.value.every(item => (item.file || item.source_path) && (item.format !== 'bin' || !!item.base_address)
        && (item.algorithm_id === '@address' ? !!item.matchedIds?.length : algorithms.value.some(algorithm => algorithm.id === item.algorithm_id))))))
))
const canTrigger = computed(() => (
  !!disk.value?.available
  && !autoBlocked.value
  && !deploymentUncertain.value
  && !triggerUncertain.value
  && !!deployedScriptName.value
  && !!deployedModel.value
  && (!(nativePackage.value || nativeHpmJob.value) || Number.isInteger(deployedPackageCrc.value))
  && (!directoryJob.value || featurePage.value == null || (featurePage.value & 8) !== 0)
  && !operationBusy.value
))

watch(
  [model, taskFormat, serialEnabled, serial, norSize, norSector, trackPackage, maxSuccessCount, issuerCredential, connectUnderReset, scriptName, packageDirectory, automaticProgramming, automaticCount, idcodeTimeout, swdClock, jtagClock, targetPart, hpmWords, algorithms, firmwares, eraseAllBeforeDownload, unlockBeforeDownload, lockAfterDownload, securityVoltageMv, optionByteChanges, hpmOfflineOtp, hpmOtpPending, programmingProtocol, ispConfig, beepOnCompletion, beepDurationMs, resetAfterDownload, resetMode, resetVoltageMv, verifyAfterDownload],
  () => {
    deployedScriptName.value = ''
    deployedModel.value = ''
    deployedPackageCrc.value = undefined
    triggerLines.value = []
  },
  { deep: true },
)

watch(finiteQuota, enabled => {
  if (enabled && effectiveModel.value === 'V3' && disk.value?.available && featurePage.value == null)
    void checkPackageCapability()
})
watch([model, scriptName, packageDirectory, idcodeTimeout, swdClock, jtagClock, verifyAfterDownload, () => ispConfig.value.baud_rate], () => {
  if (validIspBaud(ispConfig.value.baud_rate)) savedIspBaud = ispConfig.value.baud_rate
  if (IS_REMOTE) return
  localStorage.setItem(OFFLINE_STORAGE_KEY, JSON.stringify({
    model: model.value || undefined,
    scriptName: scriptName.value,
    packageDirectory: folderOverride.value,
    idcodeTimeout: idcodeTimeout.value,
    swdClock: swdClock.value, jtagClock: jtagClock.value,
    ispBaudRate: savedIspBaud,
    verifyAfterDownload: verifyAfterDownload.value,
  }))
})

watch([model, targetPart, taskFormat], () => { void refreshSecurityCapability() })
watch([ispOfflineOtp, ispOtpPending], () => {
  deployedScriptName.value = ''; deployedModel.value = ''; triggerLines.value = []
}, { deep: true })

function message(value: unknown): string {
  return value instanceof Error ? value.message : String(value)
}

function setError(value: unknown): void {
  const raw = message(value)
  error.value = raw
  errorTitle.value = ''
  errorDetail.value = displayError(raw)
  if (/offline file operation failed/i.test(raw)) {
    errorTitle.value = tr('U 盘文件更新失败', 'USB file update failed')
    errorDetail.value = tr('内容相同的文件会直接复用。请查看技术详情中的文件名；若需要替换，请关闭占用它的程序，并确认 U 盘可写后重试。', 'Identical files are reused. Check the file name in Technical details; if replacement is needed, close programs using it and confirm the USB drive is writable before retrying.')
    return
  }
  if (/Unable to connect to MKLink CDC port|could not open port|PermissionError|Access is denied|拒绝访问/i.test(raw)) {
    errorTitle.value = tr('无法连接下载器命令串口', 'Cannot connect to probe command port')
    errorDetail.value = tr('请先断开其他 WebGUI、桌面客户端或串口工具中的探针连接，确认 USB 连接正常，再点击触发测试。', 'Disconnect the probe in other WebGUI, desktop or serial tools, check the USB connection, then run the test again.')
    return
  }
  const missingFlm = raw.match(/existing FLM is missing:\s*(.+)$/i)
  if (missingFlm) {
    errorTitle.value = tr(`缺少下载算法 ${missingFlm[1]}`, `Missing flash algorithm ${missingFlm[1]}`)
    errorDetail.value = tr(
      `当前烧录顺序使用了这个 FLM，但下载器 U 盘中没有对应文件。请在固件镜像中选择可用算法，或点击“添加本地 FLM”后选择该文件。`,
      `The current flash sequence uses this FLM, but it is not on the probe USB drive. Select an available algorithm for the image, or add and select a local FLM.`,
    )
    return
  }
  if (/MICROKEEN disk is unavailable/i.test(raw)) {
    errorTitle.value = tr('未找到脱机下载器 U 盘', 'Offline probe USB drive not found')
    errorDetail.value = tr('请插入下载器 U 盘后刷新状态，再重新部署。', 'Insert the probe USB drive, refresh its status, and deploy again.')
    return
  }
  if (/missing firmware source|firmware source is unavailable/i.test(raw)) {
    errorTitle.value = tr('固件文件不可用', 'Firmware source unavailable')
    errorDetail.value = tr('请重新选择或拖入对应的 BIN / HEX / ELF / AXF 文件。', 'Choose or drop the corresponding BIN / HEX / ELF / AXF file again.')
    return
  }
  if (/local FLM source|missing uploaded FLM source|FLM source does not exist/i.test(raw)) {
    errorTitle.value = tr('本地 FLM 文件不可用', 'Local FLM file unavailable')
    errorDetail.value = tr('请重新选择该 FLM。若文件位于下载器 U 盘中也可以直接选择，部署时会先安全暂存再更新，不会原地覆盖。', 'Choose the FLM again. Files already on the probe USB drive are supported; deployment stages them safely before updating instead of overwriting in place.')
    return
  }
  if (/failed to fetch|networkerror|load failed/i.test(raw)) {
    errorTitle.value = tr('本地后端连接已中断', 'Local backend connection interrupted')
    errorDetail.value = tr('请确认右上角显示“后端正常”，然后刷新页面或重新打开 WebGUI。', 'Confirm the header shows Backend online, then refresh the page or reopen WebGUI.')
    return
  }
  if (/offline destination names must be unique/i.test(raw)) {
    errorTitle.value = tr('烧录目标文件名重复', 'Duplicate deployment file name')
    errorDetail.value = tr('请修改烧录顺序中的文件名，使每个目标文件名唯一。', 'Rename the files in the flash sequence so each deployment name is unique.')
  }
}

function clearError(): void {
  error.value = ''
  errorTitle.value = ''
  errorDetail.value = ''
}

function targetAction(target: TargetRecord): string {
  if (target.source === 'option-profile') return tr('配置选项字节', 'Configure option bytes')
  if (isHpmPart(target.part_number)) return tr('使用 ROM API', 'Use ROM API')
  return target.installed ? tr('加入算法', 'Add Algorithm') : tr('下载 Pack', 'Download Pack')
}

async function refreshDisk(quiet = false, force = false): Promise<void> {
  if (operationBusy.value) return
  if (diskRequestInFlight) {
    if (force) { diskForceRefreshPending = true; diskLoading.value = true }
    return
  }
  diskRequestInFlight = true
  diskLoading.value = !quiet || disk.value === null
  const revision = ++diskRequestRevision
  const requestedProbe = requestedDiskProbe
  try {
    let status = await (force ? offline.getStatus(requestedProbe, true) : offline.getStatus(requestedProbe))
    if (revision !== diskRequestRevision || operationBusy.value) return
    if (requestedDiskProbe && status.probes && !status.probes.some(probe => probe.probe_id === requestedDiskProbe)) {
      requestedDiskProbe = ''
      status = await offline.getStatus()
    }
    if (revision !== diskRequestRevision || operationBusy.value) return
    diskStatusFailed.value = false
    const previous = disk.value
    if (JSON.stringify(previous) !== JSON.stringify(status)) disk.value = status
    diskProbe.value = status.probe_id || ''
    if (previous?.probe_id && (previous.probe_id !== status.probe_id || previous.version !== status.version || !status.available)) {
      probeSelectionRevision++
      checkedCapability.value = null
      deployedScriptName.value = ''
      deployedModel.value = ''
      notice.value = ''
    }
    if (status.available && status.probe_id && typeof status.mkp_v1 === 'boolean') {
      checkedCapability.value = { probe_id: status.probe_id, mkp_v1: status.mkp_v1, hpm_v1: status.hpm_v1 ?? undefined,
        option_flash_regions_v1: status.option_flash_regions_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_flash_regions_v1 : undefined),
        option_pair_rdp_v1: status.option_pair_rdp_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_pair_rdp_v1 : undefined),
        option_pair_reload_v1: status.option_pair_reload_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_pair_reload_v1 : undefined),
        option_feature_page1: status.option_feature_page1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_feature_page1 : undefined),
        option_direct_word_v1: status.option_direct_word_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_direct_word_v1 : undefined),
        option_control_v1: status.option_control_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_control_v1 : undefined),
        option_power_cycle_v1: status.option_power_cycle_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_power_cycle_v1 : undefined),
        option_register_v1: status.option_register_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.option_register_v1 : undefined),
        counter_v1: status.counter_v1 ?? (checkedCapability.value?.probe_id === status.probe_id ? checkedCapability.value.counter_v1 : undefined) }
    }
    const detected = status.available ? status.model : null
    if (detected && ['V2', 'V3', 'V4'].includes(detected)) {
      if (model.value !== detected) { model.value = detected; modelChanged() }
      if ((force || (previous?.probe_id !== status.probe_id && currentFormatSupport.value === true)) && packageModel.value && (currentFormatSupport.value == null ||
        currentFormatSupport.value && featurePage.value == null)) {
        void checkPackageCapability()
      }
    } else if (hostMode.value && !model.value) {
      model.value = 'V4'
      modelChanged()
    }
  }
  catch (value) {
    if (revision !== diskRequestRevision || operationBusy.value) return
    diskStatusFailed.value = true
    probeSelectionRevision++
    checkedCapability.value = null
    deployedScriptName.value = ''
    deployedModel.value = ''
    notice.value = ''
    disk.value = { available: false, disk_path: null, python_dir: null, flm_dir: null, reason: message(value) }
    diskProbe.value = ''
  } finally {
    diskRequestInFlight = false
    diskLoading.value = false
    if (diskForceRefreshPending) {
      diskForceRefreshPending = false
      void refreshDisk(false, true)
    }
  }
}

async function checkPackageCapability() {
  const probeId = disk.value?.probe_id
  if (!probeId || !disk.value?.available) return
  const revision = probeSelectionRevision
  const requestedMode = hpmMode.value
  try {
    const identityHeaders = await selectDownloadProbe(probeId)
    const requestedPairRdp = pairRdpRequested.value
    const result = effectiveModel.value === 'V4'
      ? await offline.packageCapability(probeId, identityHeaders, requestedPairRdp, !!userWordPage.value, true)
      : effectiveModel.value === 'V3' || finiteQuota.value || serialEnabled.value ? await offline.packageCapability(probeId, identityHeaders, requestedPairRdp, !!userWordPage.value, false, true)
      : userWordPage.value ? await offline.packageCapability(probeId, identityHeaders, requestedPairRdp, true)
      : requestedPairRdp
      ? await offline.packageCapability(probeId, identityHeaders, true)
      : await offline.packageCapability(probeId, identityHeaders)
    if (revision === probeSelectionRevision && disk.value?.probe_id === probeId && result.probe_id === probeId) {
      checkedCapability.value = { ...result, option_feature_page1: result.option_feature_page1 ?? featurePage.value, option_pair_rdp_v1: requestedPairRdp ? result.option_pair_rdp_v1 : pairRdpSupport.value }
    }
  } catch (value) {
    if (revision === probeSelectionRevision && disk.value?.probe_id === probeId && hpmMode.value === requestedMode) setError(value)
  }
}

function selectDiskProbe(event: Event): void {
  requestedDiskProbe = (event.target as HTMLSelectElement).value
  diskRequestRevision++
  void refreshDisk(false, true)
}

function startDiskPolling(): void {
  if (diskPollingEnabled) return
  diskPollingEnabled = true
  const generation = ++diskPollGeneration
  const run = async () => {
    await refreshDisk(true)
    if (diskPollingEnabled && generation === diskPollGeneration) diskPollTimer = setTimeout(run, 3000)
  }
  void run()
}

function stopDiskPolling(): void {
  diskPollingEnabled = false
  diskForceRefreshPending = false
  diskPollGeneration++
  diskRequestRevision++
  if (diskPollTimer !== null) clearTimeout(diskPollTimer)
  diskPollTimer = null
}

function modelChanged(): void {
  if (effectiveModel.value === 'V2') {
    automaticCount.value = 1
  }
}

async function refreshSecurityCapability(): Promise<void> {
  const requestSequence = ++securityRequestSequence
  answerConfirmation(false)
  unlockBeforeDownload.value = false
  lockAfterDownload.value = false
  optionByteChanges.value = {}
  securityCapability.value = null
  securityLoading.value = false
  if (!model.value || !targetPart.value || hpmMode.value) return
  securityLoading.value = true
  try {
    const capability = await offline.getSecurityStatus(model.value, targetPart.value, taskFormat.value)
    if (requestSequence !== securityRequestSequence) return
    securityCapability.value = capability
    securityVoltageMv.value = capability.default_voltage_mv ?? 3300
  } catch (value) {
    if (requestSequence === securityRequestSequence) setError(value)
  } finally {
    if (requestSequence === securityRequestSequence) securityLoading.value = false
  }
}

async function toggleUnlock(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const requested = input.checked
  input.checked = unlockBeforeDownload.value
  if (!requested) {
    unlockBeforeDownload.value = false
    return
  }
  if (!securityCapability.value?.unlock_supported) return
  if (securityCapability.value.apply_method === 'direct-word') {
    if (await confirmRisk(tr(
      `解除 STM32L010 读保护将永久清除主 Flash、数据 EEPROM 和备份域。下载器将断电并恢复 ${securityVoltageMv.value} mV。确定继续？`,
      `Unlocking the STM32L010 erases main Flash, data EEPROM and the backup domain. The probe will restore ${securityVoltageMv.value} mV. Continue?`,
    ))) unlockBeforeDownload.value = true
    return
  }
  if (registerRecipe.value) {
    if (await confirmRisk(tr('解除读保护将擦除整片 Flash。确认已备份并启用擦除式解锁？',
      'Removing read protection erases the entire Flash. Confirm the backup and enable destructive recovery?'))) unlockBeforeDownload.value = true
    return
  }
  if (securityCapability.value.apply_method === 'ctrl-ap') {
    if (await confirmRisk(tr(
      'CTRL-AP 恢复会永久擦除 nRF54L15 的程序及 UICR 配置。不会切换目标供电电压。确定启用“下载前解锁”？',
      'CTRL-AP recovery permanently erases nRF54L15 program memory and UICR. Target supply voltage is unchanged. Enable Unlock before download?',
    ))) unlockBeforeDownload.value = true
    return
  }
  const voltage = `${(securityVoltageMv.value / 1000).toFixed(securityVoltageMv.value === 5000 ? 0 : 1)}V`
  const voltageWarning = securityVoltageMv.value === 5000
    ? tr('5V 可能损坏不耐受的目标板，必须确认供电路径和全部负载耐压。', '5V can damage an incompatible target; confirm the power path and voltage rating of every load. ')
    : ''
  if (await confirmRisk(tr(
    `解锁会通过下载器 VCC 以 ${voltage} 断电复位，并永久删除芯片全部 Flash 数据。${voltageWarning}该操作不可撤销，确定启用“下载前解锁”？`,
    `Unlocking power-cycles probe VCC at ${voltage} and permanently deletes all chip Flash data. ${voltageWarning}This cannot be undone. Enable Unlock before download?`,
  ))) unlockBeforeDownload.value = true
}

async function changeSecurityVoltage(event: Event): Promise<void> {
  const select = event.target as HTMLSelectElement
  const requested = Number(select.value)
  const previous = securityVoltageMv.value
  select.value = String(previous)
  if (!securityCapability.value?.voltage_options_mv.includes(requested)) return
  if (!securityRequested.value) {
    securityVoltageMv.value = requested
    return
  }
  const voltage = `${(requested / 1000).toFixed(requested === 5000 ? 0 : 1)}V`
  const warning = requested === 5000
    ? tr('5V 可能损坏不耐受的目标板，请确认目标板供电路径和全部负载均可承受 5V。', '5V can damage an incompatible target. Confirm that the target power path and every load tolerate 5V.')
    : tr(`请确认目标板需要由下载器恢复为 ${voltage} 供电。`, `Confirm that the target must be restored to ${voltage} from the probe.`)
  if (await confirmRisk(tr(
    `安全操作已启用。${warning}确定把断电恢复电压改为 ${voltage}？`,
    `A security operation is enabled. ${warning} Change the power-restore voltage to ${voltage}?`,
  ))) securityVoltageMv.value = requested
}

async function toggleEraseAll(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const requested = input.checked
  input.checked = eraseAllBeforeDownload.value
  if (!requested) {
    eraseAllBeforeDownload.value = false
    return
  }
  if (hpmMode.value || !firmwares.value.length) return
  if (await confirmRisk(tr(
    `全片擦除会在下载前永久删除烧录顺序第一个固件所对应 Flash 的全部数据，包括未被所选固件覆盖的引导程序、参数和用户数据。确定启用“下载前全片擦除”？`,
    `Chip erase permanently deletes all data from the Flash selected by the first firmware before programming, including bootloaders, parameters, and user data not covered by the selected images. Enable Chip erase before download?`,
  ))) eraseAllBeforeDownload.value = true
}

async function toggleLock(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const requested = input.checked
  input.checked = lockAfterDownload.value
  if (!requested) {
    lockAfterDownload.value = false
    return
  }
  if (!securityCapability.value?.lock_supported) return
  if (registerRecipe.value) {
    if (await confirmRisk(tr('镜像校验通过后将启用一级读保护。后续解除保护将擦除整片 Flash。启用烧后加锁？',
      'Enable level 1 read protection after image verification? Removing it later erases the entire Flash.'))) lockAfterDownload.value = true
    return
  }
  const voltage = `${(securityVoltageMv.value / 1000).toFixed(securityVoltageMv.value === 5000 ? 0 : 1)}V`
  const voltageWarning = securityVoltageMv.value === 5000
    ? tr('5V 可能损坏不耐受的目标板，必须确认供电路径和全部负载耐压。', '5V can damage an incompatible target; confirm the power path and voltage rating of every load. ')
    : ''
  if (await confirmRisk(tr(
    `加锁会在固件下载成功后写入读保护，并通过下载器 VCC 以 ${voltage} 断电复位。${voltageWarning}之后读取、RTT 和调试会受限，再次解锁将永久删除全部 Flash 数据。确定启用“下载后加锁”？`,
    `Locking enables read protection after a successful download and power-cycles probe VCC at ${voltage}. ${voltageWarning}Reading, RTT, and debugging will then be restricted; a later unlock permanently erases all Flash. Enable Lock after download?`,
  ))) lockAfterDownload.value = true
}

let targetSearchRevision = 0
async function searchTargets(openSuggestions = true): Promise<void> {
  const revision = ++targetSearchRevision
  const query = targetQuery.value.trim()
  if (!query) {
    targetBusy.value = false
    targets.value = []
    targetSuggestionsOpen.value = false
    activeTargetSuggestion.value = -1
    return
  }
  targetBusy.value = true
  clearError()
  try {
    const options = nativePackage.value ? { limit: 30, includeOptionProfiles: true } : { limit: 30 }
    const results = await online.searchTargets(query, options)
    if (revision !== targetSearchRevision) return
    targets.value = results
    activeTargetSuggestion.value = targets.value.length ? 0 : -1
    targetSuggestionsOpen.value = openSuggestions && targets.value.length > 0
  }
  catch (value) { if (revision === targetSearchRevision) setError(value) }
  finally { if (revision === targetSearchRevision) targetBusy.value = false }
}

function scheduleTargetSearch(): void {
  targetSearchRevision++
  if (targetSearchTimer !== null) clearTimeout(targetSearchTimer)
  activeTargetSuggestion.value = -1
  targetSearchTimer = setTimeout(() => { void searchTargets(true) }, 150)
}

function targetSearchFocus(): void {
  targetSuggestionsOpen.value = targets.value.length > 0
}

function targetSearchFocusOut(): void {
  setTimeout(() => {
    if (!targetSearchBox.value?.contains(document.activeElement)) targetSuggestionsOpen.value = false
  }, 0)
}

function targetSearchKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    targetSuggestionsOpen.value = false
    activeTargetSuggestion.value = -1
    return
  }
  if (!targets.value.length) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    targetSuggestionsOpen.value = true
    const delta = event.key === 'ArrowDown' ? 1 : -1
    const start = activeTargetSuggestion.value < 0 ? (delta > 0 ? -1 : 0) : activeTargetSuggestion.value
    activeTargetSuggestion.value = (start + delta + targets.value.length) % targets.value.length
    return
  }
  if (event.key === 'Enter' && targetSuggestionsOpen.value && activeTargetSuggestion.value >= 0) {
    event.preventDefault()
    if (targetBusy.value) return
    void addTargetAlgorithms(targets.value[activeTargetSuggestion.value])
  }
}

// Identical FLMs can have several RAM workspaces. Auto-match the preferred
// catalog entry once, while keeping every workspace selectable per image.
const automaticAlgorithms = computed(() => {
  const preferred: AlgorithmRow[] = []
  for (const item of algorithms.value) {
    const index = item.source_kind === 'pack' && item.content_sha256
      ? preferred.findIndex(other => other.source_kind === 'pack' && other.content_sha256 === item.content_sha256
        && other.file_name === item.file_name && other.flash_base === item.flash_base
        && other.flash_size === item.flash_size && other.processor === item.processor)
      : -1
    if (index < 0) preferred.push(item)
    else if ((!preferred[index].available && item.available)
      || (preferred[index].available === item.available && item.catalog_source === 'installed-pack'
        && preferred[index].catalog_source !== 'installed-pack')) preferred[index] = item
  }
  return preferred
})

const algorithmOptions = computed(() => algorithms.value.map(item => {
  const sameName = algorithms.value.some(other => other.id !== item.id && other.file_name === item.file_name)
  const label = sameName ? [item.file_name, item.origin, `RAM ${item.ram_base}`].filter(Boolean).join(' · ') : item.file_name
  return { id: item.id, label: item.available || item.source_kind === 'upload' ? label : `${label} · ${tr('不可用', 'unavailable')}` }
}))

function defaultBinBase(): string {
  if (hpmMode.value) return '0x80000400'
  const available = automaticAlgorithms.value.filter(item => item.available)
  const defaults = available.filter(item => item.default)
  const bases = new Set((defaults.length ? defaults : available).map(item => Number(item.flash_base)))
  if (bases.size !== 1) return ''
  return '0x' + [...bases][0].toString(16).padStart(8, '0').toUpperCase()
}

const inspections = new WeakMap<FirmwareRow, number>()
async function matchFirmware(row: FirmwareRow) {
  const revision = (inspections.get(row) || 0) + 1
  inspections.set(row, revision)
  if (row.format === 'bin' && !row.manualBase && !row.manualSelection) row.base_address = defaultBinBase()
  if (row.manualSelection || hpmMode.value) return
  const part = targetPart.value
  const base = row.format === 'bin' ? row.base_address : null
  const available = automaticAlgorithms.value.filter(item => item.flash_size && item.available)
  const known = available.filter(item => item.source_kind === 'upload' || !available.some(local =>
    local.source_kind === 'upload' && Number(local.flash_base) === Number(item.flash_base) && local.flash_size === item.flash_size))
  row.algorithm_id = ''
  row.matchedIds = []
  if (row.format !== 'bin' && automaticAlgorithms.value.length === 1 && automaticAlgorithms.value[0].source_kind === 'upload') {
    row.algorithm_id = automaticAlgorithms.value[0].id
    return
  }
  if (row.format !== 'bin' && !part && known.length > 1) {
    row.matchedIds = known.map(item => item.id)
    row.algorithm_id = '@address'
    return
  }
  if (!known.length) {
    if (automaticAlgorithms.value.length === 1) row.algorithm_id = automaticAlgorithms.value[0].id
    return
  }
  if ((!part && !(row.file && row.format === 'bin')) || (row.format === 'bin' && !base)) return
  try {
    const segments = row.file && row.format === 'bin'
      ? [{ start: Number(base), end: Number(base) + row.file.size }]
      : (row.file ? await online.inspectImage(row.file, part, base)
         : await online.inspectImagePath(row.source_path!, part, base)).segments
    if (inspections.get(row) !== revision || part !== targetPart.value || row.manualSelection) return
    const matching = known.filter(item => segments.length && segments.every(({ start, end }) =>
      start < end && start >= Number(item.flash_base) && end <= Number(item.flash_base) + item.flash_size!))
    const touched = known.filter(item => segments.some(({ start, end }) =>
      start < Number(item.flash_base) + item.flash_size! && end > Number(item.flash_base)))
    if (row.format !== 'bin' && touched.length > 1) {
      row.matchedIds = touched.map(item => item.id)
      row.algorithm_id = '@address'
    } else if (matching.length === 1 && automaticAlgorithms.value.includes(matching[0])) row.algorithm_id = matching[0].id
    else if (row.format !== 'bin' && known.length) {
      row.matchedIds = (touched.length ? touched : known).map(item => item.id)
      row.algorithm_id = '@address'
    }
  } catch (error) {
    if (inspections.get(row) === revision && part === targetPart.value) setError(error)
  }
}

function selectFirmwareAlgorithm(row: FirmwareRow): void {
  if (row.algorithm_id === '@address') {
    row.manualSelection = false
    void matchFirmware(row)
    return
  }
  row.manualSelection = !!row.algorithm_id
  if (row.format === 'bin' && !row.manualBase) {
    row.base_address = algorithms.value.find(item => item.id === row.algorithm_id)?.flash_base || ''
  }
}

function mergeAlgorithms(items: OfflineAlgorithmCandidate[]): void {
  for (const local of algorithms.value.filter(row => row.source_kind === 'upload')) {
    const workspace = items.find(item => item.content_sha256 && item.content_sha256 === local.content_sha256)
      || items.find(item => Number(item.flash_base) === Number(local.flash_base))
      || items.find(item => item.default) || items[0]
    if (workspace) local.ram_base = workspace.ram_base
  }
  for (const item of items) {
    if (item.content_sha256 && algorithms.value.some(row => row.source_kind === 'upload'
      && row.content_sha256 === item.content_sha256 && Number(row.flash_base) === Number(item.flash_base)
      && row.flash_size === item.flash_size && Number(row.ram_base) === Number(item.ram_base))) continue
    const duplicate = algorithms.value.some(existing => (
      existing.file_name.toLowerCase() === item.file_name.toLowerCase()
      && existing.flash_base === item.flash_base
      && existing.ram_base === item.ram_base
      && (existing.source_token || existing.id) === (item.source_token || item.id)
    ))
    if (!duplicate) algorithms.value.push({ ...item, file: null, source_path: null })
  }
  firmwares.value.forEach(row => { void matchFirmware(row) })
}

async function addTargetAlgorithms(target: TargetRecord): Promise<void> {
  targetSearchRevision++
  targetBusy.value = true
  clearError()
  notice.value = ''
  try {
    if (targetPart.value !== target.part_number) {
      algorithms.value = algorithms.value.filter(item => item.source_kind === 'upload')
      for (const row of firmwares.value) { row.manualSelection = false; row.algorithm_id = '' }
    }
    targetPart.value = target.part_number
    saveConsumerTarget('offline', target.part_number)
    targetQuery.value = target.part_number
    targetSuggestionsOpen.value = false
    activeTargetSuggestion.value = -1
    if (isHpmPart(target.part_number)) {
      algorithms.value = []
      firmwares.value.forEach(item => { item.algorithm_id = ''; void matchFirmware(item) })
      return
    }
    if (target.source === 'option-profile') {
      workspaceTab.value = 'configuration'
      return
    }
    if (!target.installed) await online.installPack(target.part_number)
    const items = await offline.listAlgorithms(target.part_number)
    if (targetPart.value !== target.part_number) return
    if (!items.length) throw new Error(tr(`未找到 ${target.part_number} 的 FLM 算法`, `No FLM algorithm found for ${target.part_number}`))
    mergeAlgorithms(items)
    const count = algorithms.value.filter(item => item.source_kind !== 'upload').length
    notice.value = tr(`已加入 ${count} 个 ${target.part_number} 算法候选`, `Added ${count} algorithm candidates for ${target.part_number}`)
  } catch (value) { if (targetPart.value === target.part_number) setError(value) }
  finally { if (targetPart.value === target.part_number) targetBusy.value = false }
}

async function addManualFlmSource(source: string | File): Promise<void> {
  const file = source instanceof File ? source : null
  const sourcePath = typeof source === 'string' ? source : null
  const name = file?.name || sourcePath?.split(/[\\/]/).pop() || ''
  if (!name.toLowerCase().endsWith('.flm')) {
    setError(new Error(tr('下载算法必须是 .FLM 文件', 'Flash algorithm must be an .FLM file')))
    return
  }
  const geometry = await offline.inspectFlm(source)
  const existing = geometry.content_sha256 && algorithms.value.find(item =>
    item.content_sha256 === geometry.content_sha256 && Number(item.flash_base) === geometry.flash_base
    && item.flash_size === geometry.flash_size)
  const ramBase = (existing || algorithms.value.find(item => Number(item.flash_base) === geometry.flash_base && item.available)
    || algorithms.value.find(item => item.default && item.available)
    || algorithms.value.find(item => item.available))?.ram_base || '0x20000000'
  const diskPath = disk.value?.disk_path?.replace(/[\\/]+$/, '').toLowerCase()
  const onProbe = !!(sourcePath && diskPath && sourcePath.toLowerCase().startsWith(`${diskPath}\\`))
  const row: AlgorithmRow = {
    id: existing ? existing.id : nextId('flm'),
    file_name: name,
    flash_base: '0x' + geometry.flash_base.toString(16).padStart(8, '0').toUpperCase(),
    flash_size: geometry.flash_size,
    content_sha256: geometry.content_sha256,
    default: existing ? existing.default : undefined,
    ram_base: ramBase,
    source_kind: 'upload',
    source_token: existing ? existing.source_token : null,
    origin: onProbe ? tr('下载器 U 盘文件', 'Probe USB file') : tr('本地文件', 'Local file'),
    available: true,
    on_probe: onProbe,
    file,
    source_path: sourcePath,
  }
  if (existing) algorithms.value.splice(algorithms.value.indexOf(existing), 1, row)
  else algorithms.value.push(row)
  // A missing-catalog warning can be raised before the user supplies a local
  // FLM.  Once that replacement is present, the old warning must not keep
  // blocking the offline workflow or remain visible as if discovery failed.
  clearError()
}

async function browseManualFlm(): Promise<void> {
  const errors: string[] = []
  for (const source of await pickFlmFiles()) {
    try { await addManualFlmSource(source) }
    catch (error) { errors.push(String(error)) }
  }
  await Promise.all(firmwares.value.map(matchFirmware))
  if (errors.length) setError(new Error(errors.join('\n')))
}

function addFirmwareSources(sources: Array<string | File>): void {
  for (const source of sources) {
    const path = typeof source === 'string' ? source : ''
    const file = source instanceof File ? source : null
    const name = file?.name || path.split(/[\\/]/).pop() || ''
    const suffix = name.split('.').pop()?.toLowerCase()
    if (suffix !== 'bin' && suffix !== 'hex' && suffix !== 'elf' && suffix !== 'axf') {
      setError(new Error(tr('固件支持 BIN、HEX、ELF 和 AXF', 'Select BIN, HEX, ELF or AXF firmware')))
      continue
    }
    if (ispMode.value && (suffix !== 'bin' || firmwares.value.length >= 8)) {
      setError(new Error(tr('USART ISP 支持 1–8 个 BIN 文件', 'USART ISP supports 1–8 BIN files')))
      continue
    }
    // SD destinations must be unique, including files selected from different
    // folders or the same image added at two addresses.
    const usedNames = new Set(firmwares.value.map(item => item.file_name.toLowerCase()))
    const safeName = /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(name) && !/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\./i.test(name)
      ? name : 'image-' + (firmwares.value.length + 1) + '.' + suffix
    let destinationName = safeName
    for (let copy = 2; usedNames.has(destinationName.toLowerCase()); copy++) {
      destinationName = `${safeName.slice(0, -(suffix.length + 1))}-${copy}.${suffix}`
    }
    firmwares.value.push({
      id: nextId('firmware'),
      file,
      source_path: path || null,
      source_stamp: '',
      original_name: name,
      file_name: destinationName,
      format: suffix,
      base_address: suffix === 'bin' ? defaultBinBase() : '',
      algorithm_id: '',
    })
    void matchFirmware(firmwares.value[firmwares.value.length - 1])
  }
}

function addFirmware(event: Event): void {
  const input = event.target as HTMLInputElement
  addFirmwareSources(Array.from(input.files || []))
  input.value = ''
}

async function browseFirmware(): Promise<void> {
  addFirmwareSources(await pickFirmwareFiles(true))
}

function dropFirmware(event: DragEvent): void {
  firmwareDropActive.value = false
  addFirmwareSources(Array.from(event.dataTransfer?.files || []))
}

async function startNativeDrops(): Promise<void> {
  if (stopNativeDropListener) return
  stopNativeDropListener = await listenForFirmwarePathDrops(
    paths => addFirmwareSources(paths),
    active => { firmwareDropActive.value = active },
  )
}

function stopNativeDrops(): void {
  stopNativeDropListener?.()
  stopNativeDropListener = null
  firmwareDropActive.value = false
}

async function pollFirmwareSources(): Promise<void> {
  for (const item of firmwares.value) {
    if (!item.source_path) continue
    try {
      const status = await online.getImageSourceStatus(item.source_path)
      const stamp = `${status.size}:${status.mtime_ns}:${status.sha256 ?? ''}`
      if (item.source_stamp && stamp !== item.source_stamp) {
        deployedScriptName.value = ''
        deployedModel.value = ''
        notice.value = tr(`已自动加载重新编译的 ${status.file_name}`, `Automatically loaded rebuilt ${status.file_name}`)
      }
      if (item.source_stamp && stamp !== item.source_stamp) void matchFirmware(item)
      item.source_stamp = stamp
    } catch (value) {
      setError(new Error(tr(`固件路径不可用：${message(value)}`, `Firmware path is unavailable: ${message(value)}`)))
    }
  }
}

function startSourcePolling(): void {
  if (sourcePollingEnabled) return
  sourcePollingEnabled = true
  const run = async () => {
    await pollFirmwareSources()
    if (sourcePollingEnabled) sourcePollTimer = setTimeout(run, 1000)
  }
  void run()
}

function stopSourcePolling(): void {
  sourcePollingEnabled = false
  if (sourcePollTimer !== null) clearTimeout(sourcePollTimer)
  sourcePollTimer = null
}

function moveFirmware(index: number, delta: number): void {
  const target = index + delta
  if (target < 0 || target >= firmwares.value.length) return
  const rows = [...firmwares.value]
  ;[rows[index], rows[target]] = [rows[target], rows[index]]
  firmwares.value = rows
}

function buildRequest(): {
  payload: OfflineConfigPayload
  firmwareFiles: File[]
  flmFiles: File[]
} {
  if ((!ispMode.value && !nativeHpmJob.value && !offlineClocks.value.includes(swdClock.value))
      || (selectedJtagClock.value && !offlineClocks.value.includes(selectedJtagClock.value))) {
    throw new Error(tr('请重新选择下载器支持的时钟档位。', 'Select a clock supported by the probe.'))
  }
  if (serialEnabled.value && (!serialMode.value || serialError.value || !verifyAfterDownload.value)) {
    throw new Error(serialError.value || tr('写入序列号需要启用校验的 ARM/SWD 或 HPM JTAG、UART ISP 镜像任务。', 'Serial numbers require a verified ARM/SWD or HPM JTAG or UART ISP image job.'))
  }
  const flmFiles: File[] = []
  const names = new Set<string>()
  const algorithmPayload: OfflineAlgorithmConfig[] = algorithms.value
    .filter(item => firmwares.value.length > 0 && selectedAlgorithmIds.value.has(item.id))
    .map(item => {
    let uploadIndex: number | null = null
    if (item.source_kind === 'upload') {
      if (item.file) uploadIndex = flmFiles.push(item.file) - 1
      else if (!item.source_path) throw new Error(tr(`请选择 ${item.file_name} 的 FLM 文件`, `Select the FLM file for ${item.file_name}`))
    }
    const original = item.file_name
    let fileName = original
    for (let copy = 2; names.has(fileName.toLowerCase()); copy++) fileName = original.replace(/\.flm$/i, '') + '-' + copy + '.FLM'
    names.add(fileName.toLowerCase())
    return {
      id: item.id,
      file_name: fileName,
      flash_base: item.flash_base,
      ram_base: item.ram_base,
      source_kind: item.source_kind,
      source_token: item.source_token,
      upload_index: uploadIndex,
      source_path: item.source_path,
    }
    })
  const firmwareFiles: File[] = []
  const firmwarePayload: OfflineFirmwareConfig[] = firmwares.value.map(item => {
    const uploadIndex = item.file ? firmwareFiles.push(item.file) - 1 : null
    return {
      id: item.id,
      file_name: item.file_name,
      ...(directoryJob.value && item.original_name ? { original_name: item.original_name } : {}),
      format: item.format,
      base_address: item.format === 'bin' ? item.base_address : null,
      algorithm_id: item.algorithm_id === '@address' ? '' : item.algorithm_id,
      ...(item.algorithm_id === '@address' ? { algorithm_ids: item.matchedIds } : {}),
      upload_index: uploadIndex,
      source_path: item.source_path,
    }
  })
  if (!model.value) throw new Error(tr('请选择下载器型号', 'Select a probe model'))
  return {
    payload: {
      model: model.value,
      task_format: taskFormat.value,
      ...(nativePackage.value ? { connect_under_reset: connectUnderReset.value } : {}),
      ...(useCounter.value && typeof maxSuccessCount.value === "number" ? { max_success_count: protectedBatch.value ? maxSuccessCount.value : 0 } : {}),
      ...(customGeometry.value ? { hpm_flash_geometry: { size: Number(norSize.value), sector_size: Number(norSector.value) } } : {}),
      ...(serialEnabled.value ? { serial_number: { ...serial.value } } : {}),
      programming_protocol: programmingProtocol.value,
      verify_after_download: hpmMode.value ? true : verifyAfterDownload.value,
      ...(ispMode.value ? { hpm_isp: ispConfig.value, hpm_isp_otp: ispOfflineOtp.value } : {}),
      ...(!ispMode.value && !nativeHpmJob.value ? {
        beep_on_completion: effectiveModel.value !== 'V3' && beepOnCompletion.value,
        beep_duration_ms: Number(beepDurationMs.value),
        reset_after_download: nativePackage.value && lockAfterDownload.value ? false : hpmMode.value || resetAfterDownload.value,
        ...(!hpmMode.value ? {
          ...(nativePackage.value && lockAfterDownload.value ? {} : { reset_mode: resetMode.value }),
          reset_voltage_mv: !(nativePackage.value && lockAfterDownload.value) && resetAfterDownload.value && resetMode.value === 'power_cycle' ? resetVoltageMv.value : null,
        } : {}),
      } : {}),
      ...(directoryJob.value ? { package_directory: packageDirectory.value } : {}),
      script_name: directoryJob.value ? packageFilename.value : nativePackage.value ? 'MKLINK.MKP' : scriptName.value,
      auto_download_count: effectiveModel.value === 'V4' || effectiveAuto.value ? 1 : Number(automaticCount.value),
      ...(effectiveAuto.value ? { automatic_programming: true } : {}),
      ...(selectedJtagClock.value ? { jtag_clock_hz: selectedJtagClock.value } : {}),
      ...(nativeHpmJob.value ? {} : {
        wait_idcode_timeout_ms: Number(idcodeTimeout.value), swd_clock_hz: Number(swdClock.value),
      }),
      target_part: targetPart.value || null,
      board: hpmMode.value ? hpmReferenceBoard.value || null : null,
      hpm_flash_cfg: hpmMode.value && !ispMode.value ? hpmFlashCfg.value : null,
      erase_all_before_download: eraseAllBeforeDownload.value,
      unlock_before_download: unlockBeforeDownload.value,
      lock_after_download: lockAfterDownload.value,
      security_voltage_mv: (securityRequested.value || controlRequested.value || pairRequested.value || userWordPage.value > 0) && securityCapability.value?.voltage_options_mv.length ? securityVoltageMv.value : null,
      option_bytes: optionByteChanges.value,
      hpm_user_otp: hpmOfflineOtp.value,
      algorithms: algorithmPayload,
      firmwares: firmwarePayload,
    },
    firmwareFiles,
    flmFiles,
  }
}

async function packageSourceHeaders(payload: OfflineConfigPayload): Promise<Record<string, string>> {
  const probe = disk.value?.probe_id
  return probe && payload.algorithms.some(a => a.source_kind === 'existing' || a.source_kind === 'profile')
    ? selectDownloadProbe(probe) : {}
}

async function previewRequest(request: ReturnType<typeof buildRequest>) {
  return nativePackage.value
    ? offline.preview(request.payload, request.firmwareFiles, request.flmFiles, await packageSourceHeaders(request.payload))
    : request.payload.firmwares.some(image => image.algorithm_ids?.length)
      ? offline.preview(request.payload, request.firmwareFiles, request.flmFiles)
    : hpmMode.value && request.firmwareFiles.length
      ? offline.preview(request.payload, request.firmwareFiles)
      : offline.preview(request.payload)
}

async function confirmPackageVoltage(payload: OfflineConfigPayload): Promise<boolean> {
  if ((controlRequested.value || pairRequested.value || userWordPage.value > 0) && !await confirmRisk(tr(
    `此选项任务会断开目标电源，再通过下载器恢复到 ${securityVoltageMv.value} mV。请确认目标板供电路径允许此电压。继续？`,
    `This option job cycles target power through the probe at ${securityVoltageMv.value} mV. Does the board supply path support this voltage?`,
  ))) return false
  if (payload.task_format !== 'mkp_v1' || !payload.reset_after_download || payload.reset_mode !== 'power_cycle') return true
  const mv = payload.reset_voltage_mv
  if (!mv) return false
  if (!await confirmRisk(tr(`每次执行此烧录包都会断电并恢复 ${mv} mV。确认目标板支持此电压？`,
    `Each run of this package will cycle power and restore ${mv} mV. Confirm the target supports this voltage?`))) return false
  payload.confirm_restore_voltage_mv = mv
  return true
}

async function resolveJobFormat(): Promise<boolean> {
  const probe = disk.value?.probe_id
  if (probe && packageModel.value && currentFormatSupport.value == null) {
    const revision = probeSelectionRevision
    await checkPackageCapability()
    return revision === probeSelectionRevision && disk.value?.probe_id === probe && currentFormatSupport.value != null && canBuild.value
  }
  return true
}

async function deploy(): Promise<void> {
  if (operationBusy.value || deploymentUncertain.value) return
  operationBusy.value = true
  clearError()
  notice.value = ''
  try {
    if (!await resolveJobFormat()) return
    const identityHeaders = disk.value?.probe_id ? await selectDownloadProbe(disk.value.probe_id) : {}
    const request = buildRequest()
    if (!await confirmPackageVoltage(request.payload)) return
    const checked = await previewRequest(request)
    if ((nativePackage.value || hpmBinary.value) && checked?.manifest) request.payload.expected_package_sha256 = checked.manifest.sha256
    deploymentRequestId.value = crypto.randomUUID()
    deploymentUncertain.value = true
    triggerLines.value = []
    deployedScriptName.value = ''
    deployedModel.value = ''
    const result = protectedBatch.value
      ? await offline.deploy(request.payload, request.firmwareFiles, request.flmFiles, deploymentRequestId.value, identityHeaders, issuerCredential.value!)
      : await offline.deploy(request.payload, request.firmwareFiles, request.flmFiles, deploymentRequestId.value, identityHeaders)
    deploymentUncertain.value = false
    deployedFormat.value = result.task_format ?? (request.payload.task_format === 'script' ? undefined : request.payload.task_format)
    deployedScriptName.value = result.recovered_previous ? '' : result.script_name
    triggerUncertain.value = false
    deployedPackageCrc.value = result.package_crc
    deployedModel.value = result.model
    notice.value = deploymentNotice(result)
    if (result.acquisition?.errors.length) setError(tr(`采集恢复失败：${result.acquisition.errors.join('; ')}`, `Capture restore failed: ${result.acquisition.errors.join('; ')}`))
    await refreshDisk()
  } catch (value) {
    if (value instanceof OfflineFlashApiError && value.notStarted) deploymentUncertain.value = false
    if (deploymentUncertain.value) await queryDeployment(value)
    else setError(value)
  }
  finally { operationBusy.value = false }
}

async function saveLocalPackage(): Promise<void> {
  if (!hostMode.value || operationBusy.value || protectedBatch.value) return
  operationBusy.value = true
  clearError()
  notice.value = ''
  try {
    const request = buildRequest()
    if (!await confirmPackageVoltage(request.payload)) return
    const file = await offline.exportPackage(request.payload, request.firmwareFiles, request.flmFiles)
    const name = directoryJob.value ? packageFilename.value : 'MKLINK.MKP'
    const archive = serialEnabled.value || !nativePackage.value
    if (await saveBlobFile(archive ? name.replace(/\.mkp$/i, '.zip') : name, file, 'desktop'))
      notice.value = serialEnabled.value
        ? tr('已导出 .MKP 和初始计数文件。仅在新工位首次部署时解压，已有任务请保留原计数文件。', 'Extract the package and initial counter once at a new station. Keep the existing counter when redeploying.')
        : archive ? tr('解压到下载器作业盘根目录即可使用。', 'Extract to the root of the probe volume.')
          : tr('已导出普通烧录包，可用于支持该任务的下载器。', 'Portable package exported for compatible probes.')
  } catch (error) { setError(error) }
  finally { operationBusy.value = false }
}

function deploymentNotice(result: OfflineDeployResult) {
  if (result.recovered_previous) return tr(
    `已恢复上次部署的加密包（${result.used}/${result.max_success_count}）。要按当前设置开始新批次，请再次部署。`,
    `Recovered the previous package (${result.used}/${result.max_success_count}). Deploy again to start a batch with the current settings.`,
  )
  if (result.used === 0 && result.max_success_count === 0) return tr('部署成功，新批次从 0 计数，不限次。', 'Deployed. This unlimited batch starts at zero.')
  return result.used !== undefined && result.max_success_count
    ? tr(`部署成功，累计成功 ${result.used}/${result.max_success_count}。`, `Deployed. Successful runs: ${result.used}/${result.max_success_count}.`)
    : tr('部署成功', 'Deployment succeeded')
}

let receiptTimer: ReturnType<typeof setTimeout> | undefined
let receiptClosed = false
function reconcileDeployment() {
  clearTimeout(receiptTimer)
  if (!IS_REMOTE || receiptClosed || !deploymentUncertain.value || !deploymentRequestId.value) return
  const id = deploymentRequestId.value
  const check = async (left: number) => {
    if (receiptClosed || !deploymentUncertain.value || deploymentRequestId.value !== id) return
    if (!operationBusy.value) await queryDeployment()
    if (!receiptClosed && deploymentUncertain.value && deploymentRequestId.value === id && left > 0) {
      receiptTimer = setTimeout(() => void check(left - 1), 2000)
    }
  }
  void check(10)
}

async function queryDeployment(deploymentError?: unknown): Promise<void> {
  operationBusy.value = true
  deploymentUncertain.value = true
  notice.value = ''
  deployedScriptName.value = ''
  deployedModel.value = ''
  clearError()
  try {
    const job = await offline.deploymentStatus(deploymentRequestId.value)
    if (job.state === 'succeeded' && job.result?.status === 'deployed') {
      deploymentUncertain.value = false
      deployedFormat.value = job.result.task_format
      deployedScriptName.value = job.result.script_name
      deployedPackageCrc.value = job.result.package_crc
      deployedModel.value = job.result.model
      notice.value = deploymentNotice(job.result)
    } else if (job.state === 'failed' && !job.recovery_directory) {
      deploymentUncertain.value = false
      setError(job.error ?? tr('部署失败，请检查配置。', 'Deployment failed. Check the configuration.'))
    } else {
      deploymentUncertain.value = true
      notice.value = ''
      setError(`${job.state}: ${job.error ?? tr('仍在执行，请稍后查询。', 'Still running; query again later.')} ${job.recovery_directory ?? ''}`)
    }
  } catch (value) { setError(deploymentError ?? value) }
  finally { operationBusy.value = false }
}

async function triggerOffline(): Promise<void> {
  const powerCycle = ispMode.value ? ispConfig.value.completion.reset === 'power_cycle'
    : !hpmMode.value && resetAfterDownload.value && resetMode.value === 'power_cycle'
  if (powerCycle) {
    const voltage = Number(ispMode.value ? ispConfig.value.completion.restore_voltage_mv : resetVoltageMv.value) / 1000
    if (!await confirmRisk(tr(
      `烧录完成后将断电并恢复 ${voltage}V。请确认目标板支持此电压。继续执行？`,
      `After programming, power will cycle and return to ${voltage}V. Confirm the target supports this voltage. Continue?`,
    ))) return
  }
  operationBusy.value = true
  invalidateOtp()
  clearError()
  notice.value = ''
  followOutput = true
  triggerLines.value = []
  ispConnection.value = 'idle'
  try {
    const identityHeaders = disk.value?.probe_id ? await selectDownloadProbe(disk.value.probe_id) : {}
    triggerUncertain.value = ispMode.value || nativePackage.value || nativeHpmJob.value
    const result = await offline.trigger(
      deployedModel.value as 'V2' | 'V3' | 'V4',
      deployedScriptName.value,
      (line) => {
        triggerLines.value.push(line)
        if (triggerLines.value.length > 200) triggerLines.value.shift()
        if (ispMode.value) ispConnection.value = hpmIspConnection(ispConnection.value, line)
      },
      undefined, identityHeaders, ispMode.value ? 'hpm_rom_isp_uart' : undefined,
      deployedPackageCrc.value, deployedFormat.value,
    )
    if (deployedFormat.value && result.status === 'completed' && result.receipt?.detail === 0) {
      triggerLines.value = [tr('下载器已确认完成', 'Probe confirmed completion') + ' · ' + deployedScriptName.value]
    } else if (result.lines.length) triggerLines.value = result.lines
    triggerUncertain.value = result.status === 'unknown'
    ispConnection.value = 'idle'
    if (result.status === 'completed') notice.value = tr('脱机下载执行完成', 'Offline flashing completed')
    else setError(result.status === 'unknown'
      ? tr('未收到最终结果，请在下载器确认状态，不要自动重试。', 'No final result received. Check the probe; do not automatically retry.')
      : tr('脱机下载执行失败', 'Offline flashing failed'))
    if (!triggerLines.value.length) triggerLines.value = [notice.value || errorDetail.value]
    if (result.acquisition?.errors.length) setError(tr(`采集恢复失败：${result.acquisition.errors.join('; ')}`, `Capture restore failed: ${result.acquisition.errors.join('; ')}`))
  } catch (value) {
    if (value instanceof OfflineFlashApiError && value.notStarted) triggerUncertain.value = false
    setError(value)
    if (!triggerLines.value.length) triggerLines.value = [tr('本次测试未确认成功，请查看上方错误说明。', 'Test success was not confirmed. See the error above.')]
  }
  finally { operationBusy.value = false; ispConnection.value = 'idle' }
}

async function readIspOtp(): Promise<void> {
  await requestIspOtp('read')
}
async function prepareIspOtp(changes: HpmIspOtpChange[]): Promise<void> {
  const snapshot = otpSnapshot.value
  const target_identity = snapshot?.rom_version && snapshot.soc_revision
    ? { chip_id: snapshot.chip_id, rom_version: snapshot.rom_version, soc_revision: snapshot.soc_revision } : undefined
  await requestIspOtp('batch-plan', { changes, ...(target_identity ? { target_identity } : {}) })
}
async function programIspOtp(planId: string): Promise<void> {
  if (!otpPlan.value?.qualified || !otpPlan.value.write_supported || otpPlan.value.plan_id !== planId) return
  await requestIspOtp('batch-program', { plan_id: planId, confirm_irreversible: true })
}
async function requestIspOtp(action: 'read' | 'batch-plan' | 'batch-program', payload: { changes: HpmIspOtpChange[]; target_identity?: { chip_id: number; rom_version: number; soc_revision: number } } | { plan_id: string; confirm_irreversible: boolean } | Record<string, never> = {}): Promise<void> {
  if (operationBusy.value || !ispMode.value || model.value !== 'V4'
    || !hpmOtpProfile(targetPart.value)) return
  if (action !== 'batch-plan') invalidateOtp()
  else { clearOtpPlan(); otpError.value = ''; otpResult.value = '' }
  const revision = otpRevision
  operationBusy.value = true; otpReading.value = true
  try {
    const identity = disk.value?.probe_id ? await selectDownloadProbe(disk.value.probe_id) : {}
    if (revision !== otpRevision) return
    const response = await fetch(`${API_BASE}/api/device/configuration/hpm-isp-otp/${action}`, {
      method: 'POST', headers: { ...identity, 'Content-Type': 'application/json' },
      body: JSON.stringify({ part_number: targetPart.value.toUpperCase(), model: 'V4', extended: true, ...payload }),
    })
    const body = await response.json()
    if (!response.ok) throw new Error(requestError(body.detail, response.status, 'Offline Flash'))
    if (revision !== otpRevision) return
    if (action === 'read') otpSnapshot.value = body
    else if (action === 'batch-plan') otpPlan.value = body
    else {
      const completed = body.completed.map((item: { word: number }) => item.word).join(', ')
      if (body.status === 'completed') otpResult.value = tr(`Word ${completed} 写入成功，ROM 回读一致。`, `Word ${completed} programmed; ROM readback matches.`)
      else {
        otpResult.value = completed ? tr(`已完成 Word ${completed}。`, `Completed Word ${completed}.`) : ''
        otpError.value = tr(`Word ${body.failed_word} 写入未完成：`, `Word ${body.failed_word} did not complete: `) + body.error
          + tr('。后续字未写入。请刷新确认结果，不要重试写入。', '. Later words were not programmed. Refresh to check the result; do not retry programming.')
      }
    }
  } catch (value) {
    if (revision === otpRevision) {
      clearOtpPlan()
      otpError.value = message(value) + (action === 'batch-program' ? tr('。请重新读取确认结果，不要重试写入。', '. Read the result again; do not retry programming.') : '')
    }
  } finally { operationBusy.value = false; otpReading.value = false }
}

async function syncTarget(): Promise<void> {
  if (operationBusy.value || targetBusy.value) return
  const part = consumerTarget('offline')
  if (!part) return
  targetQuery.value = part
  await searchTargets(false)
  const exact = targets.value.find(target => target.part_number === part && target.installed)
  if (exact && (targetPart.value !== part || (!hpmMode.value && !algorithms.value.length))) await addTargetAlgorithms(exact)
}
function refreshPacks(): void {
  if (operationBusy.value || targetBusy.value) return
  void searchTargets(false)
}
onMounted(async () => {
  if (IS_REMOTE) window.addEventListener('mklink:relay-restored', reconcileDeployment)
  window.addEventListener(TARGET_SELECTION_CHANGED, syncTarget)
  window.addEventListener(PACKS_CHANGED, refreshPacks)
  startDiskPolling()
  await (consumerTarget('offline') ? syncTarget() : searchTargets(false))
})
onActivated(() => {
  startDiskPolling()
  void syncTarget()
  refreshPacks()
  startSourcePolling()
  void startNativeDrops()
})
onDeactivated(() => {
  stopDiskPolling()
  invalidateOtp()
  stopSourcePolling()
  stopNativeDrops()
})
onBeforeUnmount(() => {
  stopDiskPolling()
  invalidateOtp()
  receiptClosed = true
  clearTimeout(receiptTimer)
  window.removeEventListener('mklink:relay-restored', reconcileDeployment)
  window.removeEventListener(TARGET_SELECTION_CHANGED, syncTarget)
  window.removeEventListener(PACKS_CHANGED, refreshPacks)
  targetSearchRevision++
  if (targetSearchTimer !== null) clearTimeout(targetSearchTimer)
  stopSourcePolling()
  stopNativeDrops()
})
</script>

<template>
  <div class="offline-page">
    <header class="status-strip">
      <div><span class="status-label">{{ tr('下载器', 'Probe') }}</span><b>{{ effectiveModel || tr('未选择', 'Not selected') }}</b></div>
      <div><span class="status-label">{{ tr('U 盘', 'USB Drive') }}</span><b :class="disk?.available ? 'ok' : 'bad'">{{ disk?.available ? disk.disk_path : tr('未发现', 'Not found') }}</b></div>
      <div><span class="status-label">{{ (nativePackage || nativeHpmJob) ? tr('烧录包', 'Package') : tr('脚本', 'Script') }}</span><b>{{ effectiveScriptName }}</b></div>
      <div class="status-actions">
        <button class="btn" data-testid="offline-refresh-probe" :disabled="operationBusy || diskLoading" @click="refreshDisk(false, true)">{{ diskLoading ? tr('识别中…', 'Detecting…') : tr('刷新下载器', 'Refresh Probes') }}</button>
      </div>
    </header>

    <WorkVolumePanel v-if="localIssuer && disk?.available && disk.probe_id && (Number(featurePage) & 0x20000)"
      :key="disk.probe_id" :probe-id="disk.probe_id" :model="effectiveModel || ''" :busy="operationBusy"
      @working="workVolumeBusy = $event" @blocked="workVolumeBlocked = $event" @ready="clearError()" />

    <div v-if="error" class="alert alert-error" data-testid="offline-error">
      <strong>{{ errorTitle || tr('脱机烧录无法继续', 'Offline flash could not continue') }}</strong>
      <span v-if="errorDetail" class="error-detail">{{ errorDetail }}</span>
      <details v-if="errorDetail" class="technical-error"><summary>{{ tr('技术详情', 'Technical details') }}</summary><code>{{ error }}</code></details>
    </div>
    <div v-if="selectionWarning" class="alert alert-warn" data-testid="offline-selection-warning">{{ selectionWarning }}</div>
    <div v-if="notice" class="alert alert-success">{{ notice }}</div>

    <div class="offline-layout">
      <aside class="work-panel shared-device-panel" data-testid="offline-shared-device">
        <h2 class="section-title">{{ tr('设备与连接', 'Device and connection') }}</h2>
        <fieldset :disabled="operationBusy" class="shared-controls">
        <label v-if="(disk?.probes?.length || 0) > 1" class="setting-row"><span>{{ tr('下载器', 'Probe') }}</span><select :value="diskProbe" class="form-select" data-testid="offline-probe" :disabled="diskLoading" @change="selectDiskProbe"><option value="">{{ tr('请选择下载器', 'Select a probe') }}</option><option v-for="probe in disk?.probes" :key="probe.probe_id" :value="probe.probe_id">{{ probe.alias || probe.description || probe.probe_id }} · {{ probe.port }}</option></select></label>
        <label class="setting-row"><span>{{ tr('下载器型号', 'Probe Model') }}</span><select v-model="model" class="form-select" data-testid="offline-model" :disabled="!!disk?.model && disk.available" @change="modelChanged"><option value="" disabled>{{ tr('请选择', 'Select') }}</option><option value="V2">V2</option><option value="V3">V3</option><option value="V4">V4</option></select></label>
        <p v-if="disk?.model && disk.available" class="muted" data-testid="offline-detected-model">{{ tr('已自动识别：', 'Detected: ') }}{{ disk.version || disk.model }}</p>
        <p v-else class="muted">{{ tr('插入下载器后自动识别；未识别时可手动选择型号。', 'Connect a probe to detect its model, or select a model manually when detection is unavailable.') }}</p>
        <p v-if="disk?.reason" class="muted" data-testid="offline-probe-reason">{{ disk.reason }}</p>
        <label v-if="nativePackage" class="security-option"><input v-model="connectUnderReset" type="checkbox">{{ tr('复位期间建立 SWD 连接', 'Connect SWD under reset') }}</label>
        <div class="field-title">{{ tr('芯片型号', 'Chip model') }}</div>
        <div ref="targetSearchBox" class="target-combobox" @focusout="targetSearchFocusOut">
          <div class="target-search">
            <input v-model="targetQuery" class="form-input" data-testid="offline-target-search" type="search" role="combobox" aria-autocomplete="list" :aria-controls="guiId('offline-target-suggestions')" :aria-expanded="targetSuggestionsOpen" :aria-activedescendant="targetSuggestionsOpen && activeTargetSuggestion >= 0 ? guiId(`offline-target-option-${activeTargetSuggestion}`) : undefined" :placeholder="tr('搜索型号 / 厂商 / 系列', 'Search model / vendor / family / series')" @input="scheduleTargetSearch" @focus="targetSearchFocus" @keydown="targetSearchKeydown">
            <button class="btn" :disabled="targetBusy" @click="searchTargets(true)">{{ targetBusy ? tr('搜索中…', 'Searching…') : tr('搜索器件', 'Search Targets') }}</button>
          </div>
          <div v-show="targetSuggestionsOpen && targets.length" :id="guiId('offline-target-suggestions')" class="target-results" role="listbox">
            <button v-for="(target, index) in targets" :id="guiId(`offline-target-option-${index}`)" :key="target.part_number" class="target-result" :class="{ active: index === activeTargetSuggestion || targetPart === target.part_number }" type="button" role="option" :aria-selected="targetPart === target.part_number" :disabled="targetBusy" @mouseenter="activeTargetSuggestion = index" @click="addTargetAlgorithms(target)">
              <span><b>{{ target.part_number }}</b><small>{{ target.vendor }} · {{ target.pack_id || tr('内置', 'Built-in') }}</small></span>
              <em>{{ targetAction(target) }}</em>
            </button>
          </div>
        </div>
        <p v-if="targetPart" class="selected-target"><span>{{ tr('已选器件', 'Selected target') }}</span><b>{{ targetPart }}</b></p>
        <HpmFlashConfigPanel v-if="hpmMode && !ispMode" :model-value="hpmWords" :target-part="targetPart" :reference-board="hpmReferenceBoard" :storage-error="hpmStorageError" :disabled="operationBusy || targetBusy" @update:model-value="setHpmWords" />
        <label class="setting-row protocol-row"><span>{{ tr('下载类型', 'Programming type') }}</span>
          <select v-model="programmingProtocol" class="form-select" data-testid="offline-protocol">
            <option value="debug">{{ hpmMode ? 'JTAG · ROM API' : 'SWD' }}</option>
            <option v-if="hpmMode" value="hpm_rom_isp_uart" :disabled="model !== 'V4'">USART ISP</option>
          </select>
        </label>
        <template v-if="customGeometry">
          <label class="setting-row">{{ tr('NOR 容量（字节）', 'NOR capacity (bytes)') }}<input v-model.number="norSize" class="form-input" type="number" min="256" max="268435456" data-testid="hpm-nor-size"></label>
          <label class="setting-row">{{ tr('擦除扇区（字节）', 'Erase sector (bytes)') }}<input v-model.number="norSector" class="form-input" type="number" min="256" max="65536" data-testid="hpm-nor-sector"></label>
        </template>
        <label v-if="!ispMode && nativeHpmJob" class="setting-row clock-row">
          <span>{{ tr('JTAG 时钟', 'JTAG clock') }}</span>
          <select :value="selectedJtagClock" class="form-select" data-testid="offline-jtag-clock" :disabled="!nativeClockAvailable"
            @change="jtagClock = Number(($event.target as HTMLSelectElement).value)">
            <option :value="0">{{ tr('沿用下载器时钟', 'Use probe clock') }}</option>
            <template v-if="nativeClockAvailable">
              <option v-for="hz in offlineClocks" :key="hz" :value="hz">{{ formatFlashClock(hz) }}</option>
            </template>
          </select>
        </label>
        <label v-if="!ispMode && !nativeHpmJob" class="setting-row clock-row"><span>{{ hpmMode ? 'JTAG' : 'SWD' }} {{ tr('时钟', 'clock') }}</span><select :value="offlineClocks.includes(swdClock) ? swdClock : ''" class="form-select" data-testid="offline-clock" @change="swdClock = Number(($event.target as HTMLSelectElement).value)"><option v-if="!offlineClocks.includes(swdClock)" value="" disabled>{{ formatFlashClock(swdClock) }} — {{ tr('请重新选择', 'Choose again') }}</option><option v-for="hz in offlineClocks" :key="hz" :value="hz">{{ formatFlashClock(hz) }}</option></select></label>
        <p v-if="!ispMode && !nativeHpmJob && hpmMode && disk?.available && !disk.flash_clocks_hz?.JTAG" class="muted">{{ tr('配置候选；连接所选探针可核对支持的 JTAG 档位。', 'Configuration choices. Connect the selected probe to confirm supported JTAG rates.') }}</p>
        <p v-if="effectiveModel === 'V2' && swdClock > 10000000" class="muted">{{ tr('V2 使用 20/30 MHz 需要固件支持高速时序。', 'V2 requires high-speed timing support for 20/30 MHz.') }}</p>
        <div class="security-settings" data-testid="offline-program-settings">
          <HpmIspSettings v-if="ispMode" v-model="ispConfig" />
          <template v-else>
            <label v-if="!hpmMode" class="security-option"><input v-model="verifyAfterDownload" data-testid="offline-verify" :disabled="serialEnabled" type="checkbox" />{{ tr('烧录后校验', 'Verify after programming') }}</label>
            <p v-if="!hpmMode && !verifyAfterDownload" class="muted">{{ tr('仍会检查 HEX 格式。部署时将确认下载器是否支持跳过 Flash 内容校验。', 'HEX format checks remain active. Deployment checks whether the probe supports skipping Flash content verification.') }}</p>
            <label v-if="!nativeHpmJob && effectiveModel !== 'V3'" class="security-option"><input v-model="beepOnCompletion" type="checkbox" />{{ tr('下载完成响蜂鸣器', 'Beep on completion') }}</label>
            <label v-if="!nativeHpmJob && effectiveModel !== 'V3'" class="setting-row"><span>{{ tr('蜂鸣时长（ms）', 'Beep duration (ms)') }}</span><input v-model.number="beepDurationMs" data-testid="offline-beep-duration" type="number" min="1" max="10000" step="1" class="form-input" :disabled="!beepOnCompletion" /></label>
            <label class="security-option"><input :checked="nativePackage && lockAfterDownload ? false : resetAfterDownload" type="checkbox" :disabled="hpmMode || (nativePackage && lockAfterDownload)" @change="resetAfterDownload = ($event.target as HTMLInputElement).checked" />{{ nativePackage && lockAfterDownload ? tr('由保护流程完成重载', 'Reload handled by protection') : tr('下载完成复位', 'Reset on completion') }}</label>
            <p v-if="hpmMode" class="security-reason">{{ tr('JTAG ROM API 内部自动复位，保持原有行为。', 'JTAG ROM API resets internally; existing behavior is preserved.') }}</p>
            <template v-else-if="resetAfterDownload && !(nativePackage && lockAfterDownload)">
              <label class="setting-row"><span>{{ tr('复位方式', 'Reset mode') }}</span><select v-model="resetMode" data-testid="offline-reset-mode" class="form-select"><option value="software">{{ tr('软件复位', 'Software reset') }}</option><option value="hardware">{{ tr('硬件复位', 'Hardware reset') }}</option><option value="power_cycle">{{ tr('断电复位', 'Power-cycle reset') }}</option></select></label>
              <label v-if="resetMode === 'power_cycle'" class="setting-row"><span>{{ tr('VCC 恢复电压', 'VCC restore voltage') }}</span><select v-model.number="resetVoltageMv" data-testid="offline-reset-voltage" class="form-select"><option :value="1800">1.8V</option><option :value="3300">3.3V</option><option :value="5000">5V</option></select></label>
            </template>
          </template>
          <label v-if="packageModel" class="security-option"><input :checked="effectiveAuto || autoBlocked" :disabled="!autoAvailable && !autoBlocked" @change="automaticProgramming = ($event.target as HTMLInputElement).checked" type="checkbox" data-testid="offline-auto-program">{{ tr('自动烧录（换板后继续）', 'Auto program each new board after the first button press') }}</label>
          <template v-if="effectiveModel === 'V3'">
            <p v-if="!autoAvailable" class="warning" data-testid="offline-auto-warning">{{ tr('当前 V3 未确认支持自动换板。请刷新下载器状态或升级固件。取消自动换板后可按固定板数烧录。', 'Automatic board changes are not confirmed for this V3. Refresh probe status or update firmware. Clear the option to use a fixed batch size.') }}</p>
            <p v-else-if="effectiveAuto" class="security-reason" data-testid="offline-auto-help">{{ tr('需使用支持自动换板的 V3 固件。短按一次启动，换板后自动继续。两板之间长按退出，失败或达到成功上限时停止。电脑端仅测试一板。', 'Requires V3 firmware with automatic board changes. Press once to start. Replace each board to continue. Hold between boards to stop. A failure or the success limit stops the run. PC tests run one board.') }}</p>
          </template>
          <label v-if="effectiveModel !== 'V4' && !automaticProgramming" class="setting-row"><span>{{ tr('自动烧录次数', 'Automatic Flash Count') }}</span><input v-model.number="automaticCount" data-testid="offline-automatic-count" type="number" min="1" max="9999" class="form-input" :disabled="effectiveModel === 'V2'"></label>
          <label v-if="effectiveModel !== 'V4' && !automaticProgramming && automaticCount > 1" class="setting-row"><span>{{ tr('目标连接／换板等待时间（ms）', 'Connection / board replacement timeout (ms)') }}</span><input v-model.number="idcodeTimeout" data-testid="offline-connection-timeout" type="number" min="500" max="600000" step="500" class="form-input"></label>
          <p v-if="effectiveModel === 'V4' && !autoAvailable" class="warning">{{ ispMode && !ispUuidSupported(targetPart) ? tr('此型号尚未确认可用出厂 UUID 识别换板。', 'Board changes require a verified factory UUID for this target.') : tr('当前下载方式或固件不支持自动换板。', 'Automatic board changes are unavailable for this mode or firmware.') }}</p>
          <template v-if="packageModel">
            <label class="security-option count-toggle"><input v-model="trackPackage" :disabled="(!finiteQuota && (!counterEligible || counterSupport === false)) || (ispMode && effectiveAuto)" type="checkbox" data-testid="offline-count-track">{{ tr('限制成功次数（自动加密）', 'Limit successful runs (encrypt package)') }}</label>
            <label class="setting-row"><span>{{ tr('累计成功上限（0 为不限）', 'Success limit (0 = unlimited)') }}</span>
              <input v-model.number="maxSuccessCount" :disabled="!trackPackage" @input="trackOverride = true" class="form-input" type="number" min="0" max="999999" step="1" data-testid="offline-count-limit"></label>
            <p v-if="!validCount" class="warning" role="alert">{{ tr('请输入 0 到 999999 的整数。', 'Enter a whole number from 0 to 999999.') }}</p>
            <p v-if="finiteQuota && secureQuotaCapable && !newBatchSupported" class="warning">{{ tr('加密包从零计数需要升级下载器固件。', 'Update the probe firmware to start a new encrypted batch.') }}</p>
            <p v-if="serialEnabled" class="security-reason">{{ tr('重新部署原始固件后，序列号从起始值重新分配。新批次需要连续编号时，请先修改起始值。', 'Redeploying the source image restarts serial numbers at the configured start. Adjust it for consecutive batches.') }}</p>
            <div v-if="finiteQuota" class="issuer-field">
              <template v-if="secureQuotaCapable && quotaStagingSupported && localIssuer">
                <div class="issuer-heading">
                  <span :id="guiId('issuer-label')">{{ tr('制包方凭据', 'Issuer credential') }}</span>
                  <button v-if="issuerCredential || issuerError" type="button" class="issuer-clear" :disabled="savingCredential || operationBusy"
                    :aria-label="tr('清除凭据选择', 'Clear credential selection')" @click="issuerCredential = null; issuerError = ''">{{ tr('清除', 'Clear') }}</button>
                </div>
                <div class="issuer-actions" role="group" :aria-labelledby="guiId('issuer-label')">
                  <label class="btn issuer-picker">{{ tr('选择凭据', 'Select credential') }}
                    <input type="file" accept=".mkkey" data-testid="offline-issuer-file" :disabled="savingCredential || operationBusy" :aria-describedby="guiId('issuer-status')" @change="selectIssuerCredential">
                  </label>
                  <button type="button" class="btn" :disabled="savingCredential || operationBusy" @click="createIssuerCredential">{{ tr('生成凭据', 'Create credential') }}</button>
                </div>
              </template>
              <p v-if="hostMode && protectedBatch" class="warning">{{ tr('请连接已配对或待配对的下载器以生成加密限次包。', 'Connect the intended probe to issue an encrypted quota package.') }}</p>
              <p v-if="secureQuotaCapable && !quotaStagingSupported" class="warning">{{ tr('请升级下载器固件以部署限次包。', 'Update the probe firmware to deploy quota packages.') }}</p>
              <p v-else-if="secureQuotaCapable && !localIssuer" class="warning">{{ tr('请在制包电脑上连接下载器并选择凭据。', 'Connect the probe to the issuing computer to select a credential.') }}</p>
              <p :id="guiId('issuer-status')" class="issuer-status" :class="{ warning: issuerError }" :role="issuerError ? 'alert' : 'status'"
                data-testid="offline-issuer-status" :title="issuerCredential?.name">{{ issuerError || issuerCredential?.name || tr('未选凭据，本次不限次。', 'No credential selected. Runs are unlimited.') }}</p>
            </div>
          </template>
          <p v-if="hpmBinary && disk?.available && featurePage != null && !hpmTransportSupport" class="warning">
            {{ tr('请升级V4 固件，以支持当前 HPM 下载方式的加密限次和序列号。', 'Update the V4 probe firmware for quota and serial support on this HPM interface.') }}
          </p>
          <template v-if="serialMode || serialEnabled">
            <label class="security-option"><input v-model="serialEnabled" type="checkbox" data-testid="offline-serial">{{ tr('写入目标序列号', 'Write target serial number') }}</label>
            <template v-if="serialEnabled">
              <label class="setting-row"><span>{{ tr('Flash 写入地址', 'Flash address') }}</span>
                <input v-model.trim="serial.address" class="form-input" :placeholder="hpmMode ? '0x80001000' : '0x08001000'" data-testid="serial-address"></label>
              <label class="setting-row"><span>{{ tr('编码', 'Encoding') }}</span>
                <select v-model="serial.encoding" class="form-select" data-testid="serial-encoding">
                  <option value="binary_le">{{ tr('二进制（小端）', 'Binary (little-endian)') }}</option>
                  <option value="binary_be">{{ tr('二进制（大端）', 'Binary (big-endian)') }}</option>
                  <option value="ascii_decimal">{{ tr('ASCII 十进制', 'ASCII decimal') }}</option>
                  <option value="ascii_hex">{{ tr('ASCII 十六进制（大写）', 'ASCII hexadecimal (uppercase)') }}</option>
                </select></label>
              <label class="setting-row"><span>{{ tr('宽度（字节）', 'Width (bytes)') }}</span>
                <input v-model.number="serial.width" class="form-input" type="number" min="1" :max="serial.encoding.startsWith('binary') ? 4 : 32" data-testid="serial-width"></label>
              <label class="setting-row"><span>{{ tr('起始值', 'Starting value') }}</span>
                <input v-model.number="serial.start" class="form-input" type="number" min="0" max="4294967295" data-testid="serial-start"></label>
              <label class="setting-row"><span>{{ tr('步长', 'Increment') }}</span>
                <input v-model.number="serial.step" class="form-input" type="number" min="1" max="4294967295" data-testid="serial-step"></label>
              <p class="security-reason">{{ tr('请在固件使用的扇区内预留序列号字段。序列号随程序一起烧录，校验成功后按步长递增。', 'Reserve the serial field in sectors used by the firmware image. The serial number is programmed with the firmware and advances by the configured step after successful verification.') }}</p>
              <p v-if="serialError" class="warning" role="alert">{{ serialError }}</p>
              <p v-if="!serialMode || (disk?.available && !serialSupported)" class="warning">{{ tr('部署序列号任务需要支持写入序列号的V3/V4 固件。', 'Deployment requires V3/V4 firmware with serial number support.') }}</p>
            </template>
          </template>
          <OfflinePackageCounter v-if="disk?.available && disk.probe_id && counterSupport"
            :key="disk.probe_id" :probe-id="disk.probe_id" :preferred="deployedScriptName" />
        </div>
        </fieldset>
      </aside>
      <main class="programming-workspace">
    <div class="workspace-tabs" role="tablist" :aria-label="tr('烧录工作区', 'Programming workspace')">
      <button :id="guiId('offline-image-tab')" role="tab" :aria-selected="workspaceTab === 'image'" :aria-controls="guiId('offline-image-panel')" :disabled="operationBusy" data-testid="offline-image-tab" @click="workspaceTab = 'image'; clearOtpPlan()">{{ tr('镜像烧写', 'Image programming') }}</button>
      <button :id="guiId('offline-configuration-tab')" role="tab" :aria-selected="workspaceTab === 'configuration'" :aria-controls="guiId('offline-configuration-panel')" :disabled="operationBusy" data-testid="offline-configuration-tab" @click="workspaceTab = 'configuration'">{{ hpmMode ? tr('OTP 操作', 'OTP operations') : tr('选项字配置', 'Option bytes') }}</button>
    </div>
        <div v-show="workspaceTab === 'image'" :id="guiId('offline-image-panel')" role="tabpanel" :aria-labelledby="guiId('offline-image-tab')" class="image-workspace">
      <section class="work-panel firmware-panel" :class="{ dragging: firmwareDropActive }" data-testid="offline-firmware-drop-zone" @dragenter.prevent="firmwareDropActive = true" @dragover.prevent="firmwareDropActive = true" @dragleave.prevent="firmwareDropActive = false" @drop.prevent="dropFirmware">
        <div class="panel-heading step-heading"><div class="step-title"><h2>{{ tr('固件镜像', 'Firmware images') }}</h2></div>
          <div class="image-actions">
            <button v-if="!hpmMode" class="btn btn-sm" type="button" data-testid="offline-add-flm" :disabled="operationBusy" @click="browseManualFlm">{{ tr('添加本地 FLM', 'Add Local FLM') }}</button>
            <button class="btn btn-sm" type="button" :disabled="operationBusy" @click="browseFirmware">{{ tr('添加固件', 'Add Firmware') }}</button>
          </div><input class="visually-hidden" data-testid="offline-firmware-input" type="file" multiple accept=".bin,.hex,.elf,.axf" @change="addFirmware"></div>
        <p v-if="hpmMode && !ispMode" class="empty-state">{{ tr('HPM HEX 需要 V4 支持按文件内的绝对地址烧录。BIN 需填写基地址。HEX 未覆盖的完整扇区保留，覆盖扇区内的空隙会擦除。', 'HPM HEX requires V4 support for programming absolute file addresses. BIN requires a base address. Untouched sectors are preserved. Gaps within touched sectors are erased.') }}</p>
        <div class="firmware-list">
          <div v-for="(item, index) in firmwares" :key="item.id" class="firmware-row" data-testid="offline-firmware-row">
            <div class="sequence-number">{{ ispMode ? 'BIN' : index + 1 }}</div>
            <div class="firmware-fields">
              <small v-if="item.original_name && item.original_name !== item.file_name" class="file-name">{{ tr('源文件', 'Source file') }} · {{ item.original_name }}</small>
              <input v-model="item.file_name" class="compact-input mono file-name">
              <select v-if="!hpmMode" v-model="item.algorithm_id" @change="selectFirmwareAlgorithm(item)" class="compact-input" :aria-label="tr('固件使用的 FLM', 'FLM for this image')">
                <option v-if="item.format !== 'bin' && automaticAlgorithms.length > 1 || item.algorithm_id === '@address'" value="@address">{{ tr('按地址匹配 FLM', 'Match FLMs by address') }}</option>
                <option value="" disabled>{{ tr('选择 FLM', 'Select FLM') }}</option>
                <option v-for="option in algorithmOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
              </select>
              <span v-else class="embedded-address">{{ ispMode ? 'USART ISP' : 'HPM ROM API' }}</span>
              <input v-if="item.format === 'bin'" v-model="item.base_address" @change="item.manualBase = true; item.manualSelection = false; matchFirmware(item)" class="compact-input mono" :placeholder="tr('BIN 基地址', 'BIN base address')">
              <span v-else class="embedded-address">{{ tr('HEX 文件内地址', 'Address embedded in HEX') }}</span>
              <small v-if="item.algorithm_id === '@address'" class="file-name">{{ algorithms.filter(algorithm => item.matchedIds?.includes(algorithm.id)).map(algorithm => algorithm.file_name).join(' · ') }}</small>
            </div>
            <div class="row-actions">
              <button v-if="!ispMode" class="icon-command" :title="tr('上移', 'Move up')" :disabled="index === 0" @click="moveFirmware(index, -1)">↑</button>
              <button v-if="!ispMode" class="icon-command" :title="tr('下移', 'Move down')" :disabled="index === firmwares.length - 1" @click="moveFirmware(index, 1)">↓</button>
              <button class="icon-command" :title="tr('移除固件', 'Remove firmware')" @click="firmwares.splice(index, 1)">×</button>
            </div>
          </div>
          <p v-if="!firmwares.length" class="empty-state">{{ ispMode ? tr('添加 1–8 个 BIN 文件，并逐个填写写入地址。', 'Add 1–8 BIN files and enter their write addresses.') : tr('拖拽 BIN / HEX / ELF / AXF 到此工作区，或点击“添加固件”。仅配置选项字节时无需添加固件。', 'Drop BIN / HEX / ELF / AXF here, or click Add Firmware. Option-only configuration needs no firmware file.') }}</p>
        </div>
      </section>


        </div>
        <section v-show="workspaceTab === 'configuration'" :id="guiId('offline-configuration-panel')" role="tabpanel" :aria-labelledby="guiId('offline-configuration-tab')" class="configuration-workspace">
      <HpmIspOtpPanel v-if="ispMode && model === 'V4' && hpmOtpProfile(targetPart)"
        :key="`${model}:${targetPart}:${diskProbe}`" deployment :active="workspaceTab === 'configuration'" :part-number="targetPart" :snapshot="otpSnapshot" :plan="otpPlan" :result="otpResult" :busy="otpReading" :disabled="operationBusy || triggerUncertain"
        :error="otpError" @read="readIspOtp" @prepare="prepareIspOtp" @program="programIspOtp" @invalidate="clearOtpPlan" @configuration="setIspOfflineOtp" />
      <p v-else-if="ispMode" class="muted">{{ tr('当前型号尚未开放 UART OTP 配置。', 'UART OTP configuration is not available for this target.') }}</p>
      <HpmOfflineOtpPanel v-else-if="model === 'V4' && hpmJtagOtpProfile(targetPart)"
        :key="`${model}:${targetPart}:${diskProbe}`" :active="workspaceTab === 'configuration'" :part-number="targetPart" :probe-id="diskProbe"
        :disabled="operationBusy || triggerUncertain" @change="setHpmOfflineOtp" />
      <DeviceConfigurationPanel v-else-if="workspaceTab === 'configuration' && !ispMode" expanded v-model:changes="optionByteChanges" :has-firmware="firmwares.length > 0" :task-format="taskFormat" :part-number="targetPart" :model="model" :unlock-before-download="unlockBeforeDownload" :lock-after-download="lockAfterDownload" />
        </section>
          <section class="work-panel production-panel">
            <h2 class="section-title">{{ tr('烧录选项', 'Programming options') }}</h2>
            <fieldset :disabled="operationBusy" class="shared-controls">
        <label v-if="directoryJob" class="setting-row"><span>{{ tr('U 盘目录', 'USB folder') }}</span><input v-model="packageDirectory" class="form-input" data-testid="offline-job-folder"></label>
        <small v-if="folderError" class="folder-hint bad" role="alert" data-testid="offline-folder-error">{{ folderError }}</small>
        <label v-if="!nativePackage && !nativeHpmJob" class="setting-row script-name-row"><span>{{ tr('脚本文件名', 'Script File Name') }}</span><input :value="effectiveScriptName" @input="scriptName = ($event.target as HTMLInputElement).value" class="form-input mono" data-testid="offline-script-name" :disabled="effectiveModel !== 'V4'"></label>
        <div v-if="!ispMode">
        <details class="erase-disclosure">
          <summary class="erase-heading">
            <span>{{ tr('擦除与安全操作', 'Erase and Security Operations') }}</span>
            <em v-if="securityLoading">{{ tr('正在检查器件支持…', 'Checking target support…') }}</em>
            <em v-else-if="securityCapability" :class="securityCapability.supported ? 'ok' : 'bad'">{{ securityCapability.supported ? (securityCapability.apply_method === 'ctrl-ap' ? tr('CTRL-AP 恢复', 'CTRL-AP recovery') : tr('支持加锁/解锁', 'Lock/unlock supported')) : tr('加锁/解锁未支持', 'Lock/unlock unsupported') }}</em>
          </summary>
          <label class="security-option">
            <input data-testid="offline-erase-all" type="checkbox" :aria-describedby="guiId('offline-erase-all-hint')" :checked="eraseAllBeforeDownload" :disabled="hpmMode || !firmwares.length" @change="toggleEraseAll">
            <span>{{ tr('下载前全片擦除（第一个固件对应的 Flash）', 'Chip erase before download (Flash selected by first firmware)') }}</span>
          </label>
          <p v-if="!hpmMode" :id="guiId('offline-erase-all-hint')" class="security-reason" :class="{ 'erase-all-warning': eraseAllBeforeDownload }" data-testid="offline-erase-all-hint">{{ tr('默认按扇区擦除，通常无需勾选全片擦除。全片擦除会显著增加烧录时间。', 'Sector erase is used by default; chip erase is usually unnecessary. Chip erase significantly increases programming time.') }}</p>
          <label class="security-option">
            <input data-testid="offline-unlock" type="checkbox" :checked="unlockBeforeDownload" :disabled="!securityCapability?.unlock_supported" @change="toggleUnlock">
            <span>{{ tr('下载前解锁（永久擦除全部 Flash）', 'Unlock before download (permanently erases all Flash)') }}</span>
          </label>
          <label class="security-option">
            <input data-testid="offline-lock" type="checkbox" :checked="lockAfterDownload" :disabled="!securityCapability?.lock_supported" @change="toggleLock">
            <span>{{ tr('下载成功后加锁', 'Lock after successful download') }}</span>
          </label>
          <label v-if="securityCapability?.voltage_options_mv.length" class="setting-row security-voltage"><span>{{ tr('断电恢复电压', 'Power Restore Voltage') }}</span><select :value="securityVoltageMv" class="form-select" data-testid="offline-security-voltage" @change="changeSecurityVoltage"><option v-for="voltage in securityCapability.voltage_options_mv" :key="voltage" :value="voltage">{{ (voltage / 1000).toFixed(voltage === 5000 ? 0 : 1) }} V</option></select></label>
          <p v-if="userWordPage && disk?.available && !userWordReady" class="security-reason">{{ tr('请检查下载器能力。此任务需要支持 USER 选项字及对应容量编码的固件。', 'Check probe capabilities. This job needs USER word and matching density support.') }}</p>
          <p v-if="securityLoading" class="security-reason">{{ tr('正在按下载器型号和已选器件加载安全操作白名单。', 'Loading the security-operation whitelist for the probe and selected target.') }}</p>
          <p v-else-if="securityCapability && !securityCapability.supported" class="security-reason">{{ securityCapability.reason }}</p>
          <p v-else-if="securityCapability?.required_capability === 'OPTION_POWER_CYCLE_V1=1'" class="security-reason">{{ tr('G474 保护任务要求下载器支持受控断电重载。旧 V4 会在擦写前拒绝此包。', 'G474 protection requires verified power cycling. Older V4 firmware rejects this package before writing.') }}</p>
          <p v-else-if="securityCapability?.apply_method === 'register-v3' && !securityCapability.unlock_supported" class="security-reason">{{ tr('RDP0 且安全扩展关闭时可修改 STOP 和 Standby 复位选项。', 'STOP and Standby reset options require RDP level 0 and security extensions disabled.') }}</p>
          <p v-else-if="securityCapability?.apply_method === 'register-v3'" class="security-reason">{{ tr('固件需支持 OPTION_CONTROL_V1。任务按所选电压恢复供电；解除读保护会擦除整片 Flash。', 'Firmware must support OPTION_CONTROL_V1. The probe restores the selected supply voltage. Removing read protection erases the entire Flash.') }}</p>
          <p v-else-if="pairRdpRequested && pairRdpSupport === false" class="security-reason">{{ tr('下载器固件缺少 F0/F3 读保护任务所需的扩展能力。', 'Probe firmware lacks the extended capability for F0/F3 read protection.') }}</p>
          <p v-else-if="securityCapability?.apply_method === 'direct-word'" class="security-reason">{{ tr('STM32L010 解锁将清除主 Flash、数据 EEPROM 和备份域，部署需要 OPTION_DIRECT_WORD_V1。', 'STM32L010 recovery erases main Flash, data EEPROM and the backup domain. Deployment requires OPTION_DIRECT_WORD_V1.') }}</p>
          <p v-else-if="registerRecipe" class="security-reason">{{ registerSupport === false ? tr('当前下载器固件未提供寄存器选项功能。', 'This probe firmware lacks register option support.') : tr('部署需要 OPTION_REGISTER_V1。解除读保护会擦除整片 Flash，加锁前必须校验镜像。', 'Deployment requires OPTION_REGISTER_V1. Unlock erases the entire Flash. Lock requires a verified image.') }}</p>
          <p v-else-if="securityCapability?.apply_method === 'ctrl-ap'" class="security-reason">{{ tr('需要支持 CTRL-AP 恢复命令的 V4 固件；恢复会擦除程序及 UICR，随后重新烧录。不支持下载后加锁。', 'Requires V4 firmware with CTRL-AP recovery. Recovery erases program memory and UICR before reprogramming. Lock after download is unsupported.') }}</p>
          <p v-else-if="securityCapability?.supported" class="security-reason">{{ tr('解锁会检查器件身份和容量。加锁在镜像校验成功后执行。', 'Unlock checks the device identity and capacity. Lock runs after successful image verification.') }}</p>
        </details>
        </div>
            </fieldset>
          </section>
        <section class="deployment-toolbar" :aria-label="tr('部署与测试', 'Deploy and test')">
        <p v-if="ispMode && ispOtpPending" data-testid="offline-otp-summary">{{ ispOfflineOtp ? tr(`镜像 + OTP（${ispOfflineOtp.words.length} 个字）将一起部署`, `Images + OTP (${ispOfflineOtp.words.length} words) will be deployed together`) : tr('OTP 配置尚未确认，请在 OTP 操作中检查并确认。', 'Review and confirm the OTP configuration in OTP operations.') }}</p>
        <p v-if="!ispMode && hpmOtpPending" data-testid="offline-jtag-otp-summary">{{ hpmOfflineOtp ? tr('镜像校验成功后执行已确认的用户 OTP 配置。', 'Apply the confirmed user OTP configuration after image verification succeeds.') : tr('OTP 配置尚未确认，请在 OTP 操作中检查并确认。', 'Review and confirm the OTP configuration in OTP operations.') }}</p>
        <div class="deploy-actions">
          <button v-if="!probePresent" class="btn btn-primary" data-testid="offline-export"
            :disabled="!hostMode || operationBusy || !canBuild || protectedBatch || selectedAlgorithms.some(a => a.source_kind === 'existing')" @click="saveLocalPackage">{{ tr('下载到电脑', 'Download to computer') }}</button>
          <button v-else class="btn btn-primary" data-testid="offline-deploy" :disabled="operationBusy || !canBuild || !disk?.available || deploymentUncertain || needsHpmFilenameUpdate || (serialEnabled && !serialSupported) || (useCounter && counterSupport !== true) || (registerRequested && registerSupport !== true) || (needsPowerCycleFeature && powerCycleSupport !== true) || (controlRequested && controlSupport !== true) || (directRequested && (directSupport !== true || !userWordReady)) || (pairRequested && pairSupport !== true) || (pairRdpRequested && pairRdpSupport !== true) || (securityRequested && securityCapability?.requires_flash_regions && regionsSupport !== true)" @click="deploy">{{ tr('部署到下载器', 'Deploy to probe') }}</button>
          <span v-if="needsHpmFilenameUpdate" class="warning" data-testid="offline-hpm-filename-update">{{ tr('请升级下载器固件，以部署同名 .MKP 烧录包。', 'Update the probe firmware to deploy HPM jobs with the .MKP filename.') }}</span>
          <span v-else-if="directoryJob && featurePage != null && !(featurePage & 8)" class="muted">{{ tr('当前固件需在下载器屏幕上启动此目录中的任务。', 'Start this folder’s job on the probe screen with this firmware.') }}</span>
          <span v-if="directoryJob && deployedScriptName" class="muted">{{ deployedScriptName }}</span>
          <button class="btn" data-testid="offline-trigger" :disabled="!canTrigger" @click="triggerOffline">{{ effectiveAuto ? tr('测试一板', 'Test one board') : tr('触发测试', 'Run Test') }}</button>
        </div>
        <p v-if="ispMode && ispConnection !== 'idle'" role="status" data-testid="isp-connection" :class="ispConnection === 'waiting' ? 'bad' : 'ok'">
          <span aria-hidden="true">{{ ispConnection === 'waiting' ? '○' : '●' }}</span>
          {{ ispConnection === 'waiting' ? tr('等待 ISP 上线', 'Waiting for ISP to come online') : tr('ISP 在线', 'ISP online') }}
        </p>
        <p v-if="triggerUncertain && !operationBusy" role="alert">{{ tr('运行结果未确认，请查看下载器状态；已禁止再次触发。', 'Execution result is unconfirmed. Check the probe; triggering again is disabled.') }}</p>
        <div v-if="deploymentUncertain" class="deployment-query" role="status">
          <p>{{ tr('部署结果暂未确认，请检查连接后重试查询。', 'Deployment result is unconfirmed. Check the connection and retry the status check.') }}</p>
          <button class="btn" data-testid="deployment-query" :disabled="operationBusy" @click="queryDeployment()">{{ tr('重试查询', 'Retry status check') }}</button>
          <button v-if="deploymentUncertain" class="btn" :disabled="operationBusy" @click="deploymentUncertain = false; deploymentRequestId = ''">{{ tr('已核查磁盘，允许新部署', 'Disk inspected; allow a new deployment') }}</button>
        </div>
        </section>
    <section class="run-workspace" :aria-label="tr('运行输出', 'Run output')">
        <div class="trigger-output" data-testid="trigger-output">
          <div class="output-title">{{ tr('运行输出', 'Run output') }}</div>
          <pre ref="triggerLog" class="trigger-log" @scroll="trackOutputPosition">{{ displayedTriggerLines.join('\n') || tr('等待触发测试', 'Waiting to run test') }}</pre>
        </div>
    </section>
      </main>
    </div>
    <ConfirmationDialog v-if="confirmationMessage !== null" :message="confirmationMessage" @answer="answerConfirmation" />
  </div>
</template>

<style scoped>
.security-option.count-toggle { margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border-subtle); }
.issuer-field {
  display: grid;
  gap: 7px;
  min-width: 0;
  margin: 0 0 12px;
}
.issuer-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; color: var(--muted); font-size: 12px; }
.issuer-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.issuer-actions .btn { display: flex; align-items: center; justify-content: center; min-height: 30px; padding: 4px 6px; box-sizing: border-box; text-align: center; }
.issuer-picker { position: relative; min-width: 0; overflow: hidden; cursor: pointer; }
.issuer-picker input[type="file"] { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; }
.issuer-picker:focus-within { outline: 2px solid var(--accent); outline-offset: 2px; }
.issuer-clear { padding: 1px 3px; border: 0; background: transparent; color: var(--accent); font: inherit; cursor: pointer; }
.issuer-clear:hover { text-decoration: underline; }
.issuer-field p { margin: 0; }
.issuer-status { min-width: 0; overflow-wrap: anywhere; font-size: 11px; line-height: 1.45; }
.issuer-status:not(.warning) { color: var(--muted); }
.issuer-status[title]:not(.warning) { color: var(--fg); }
.erase-disclosure { margin: 8px 0 0; padding: 0; }
.erase-heading { cursor: pointer; color: var(--fg); font-size: 12px; font-weight: 600; }
.erase-heading::marker { color: var(--muted); }
.erase-heading em { margin-inline-start: 8px; font-size: 10px; font-style: normal; font-weight: normal; }



.folder-hint { display: block; margin: 0 0 10px; color: var(--muted); }
.workspace-tabs{display:flex;gap:3px;border-bottom:1px solid var(--border)}.workspace-tabs button{padding:12px 22px;background:var(--surface);border:1px solid var(--border);border-bottom:0;border-radius:7px 7px 0 0;color:var(--muted);cursor:pointer;font-size:13px}.workspace-tabs button[aria-selected=true]{background:var(--bg);color:var(--accent);box-shadow:inset 0 -2px var(--accent)}.workspace-tabs button:disabled{opacity:.5;cursor:default}.configuration-workspace{min-width:0}

.trigger-output{margin-top:8px;border:1px solid var(--border);border-radius:5px;overflow:hidden}.trigger-output .trigger-log{margin:0;border-radius:0;min-height:100px;white-space:pre-wrap}
.firmware-panel{outline:2px solid transparent;outline-offset:-2px}.firmware-panel.dragging{outline-color:var(--accent);background:color-mix(in srgb,var(--accent) 8%,var(--surface))}.visually-hidden{position:absolute!important;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.deployment-query{display:flex;flex-wrap:wrap;gap:7px;margin:10px 0;padding:10px;border:1px solid var(--border);border-radius:5px}.deployment-query label{width:100%;font-size:11px;color:var(--muted)}.deployment-query input{margin-top:5px}.deployment-query p{margin:0;font-size:11px;line-height:1.5;color:var(--muted)}.offline-page{min-height:0;display:flex;flex-direction:column;gap:10px}.status-strip{display:flex;align-items:center;gap:28px;min-height:46px;padding:8px 14px;border:1px solid var(--border);border-radius:6px;background:var(--surface)}.status-strip>div{display:flex;align-items:baseline;gap:8px;min-width:0}.status-strip b{font-size:12px;font-family:var(--font-mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.status-label{font-size:11px;color:var(--muted)}.status-actions{margin-left:auto}.ok{color:var(--success)}.bad{color:var(--danger)}.error-detail{display:block;margin-top:4px}.technical-error{margin-top:6px;color:var(--muted);font-size:11px}.technical-error code{display:block;margin-top:4px;white-space:pre-wrap;word-break:break-word;font:11px/1.45 var(--font-mono)}.offline-workspace{display:grid;grid-template-columns:minmax(260px,.9fr) minmax(360px,1.25fr) minmax(300px,1fr);gap:10px;min-height:620px}.work-panel{min-width:0;min-height:0;padding:14px;border:1px solid var(--border);border-radius:6px;background:var(--surface);overflow:auto}.panel-heading{height:34px;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;border-bottom:1px solid var(--border-subtle);margin-bottom:10px}.panel-heading h2{font-size:14px}.file-button{position:relative;overflow:hidden}.file-button input{position:absolute;inset:0;opacity:0;cursor:pointer}.target-search{display:grid;grid-template-columns:1fr auto;gap:6px}.target-results{display:grid;gap:5px;max-height:150px;overflow:auto;margin:8px 0 12px}.target-result{display:flex;align-items:center;justify-content:space-between;text-align:left;padding:7px 9px;border:1px solid var(--border);border-radius:5px;background: var(--input-bg, #fff);color:var(--fg);cursor:pointer}.target-result span{display:grid}.target-result small{font-size:10px;color:var(--muted)}.target-result em{font-style:normal;font-size:10px;color:var(--accent)}.hpm-mode{padding:12px;border:1px solid var(--border);border-radius:5px;background:var(--bg);color:var(--success);font-size:12px}.firmware-list{display:grid;gap:7px}.firmware-row{border:1px solid var(--border);border-radius:5px;background:var(--input-bg)}.compact-input{width:100%;height:27px;padding:0 7px;border:1px solid var(--border);border-radius:4px;background: var(--input-bg, #fff);color:var(--fg);min-width:0}.mono{font-family:var(--font-mono)}.icon-command{width:27px;height:27px;border:1px solid var(--border);border-radius:4px;background:transparent;color:var(--muted);cursor:pointer}.icon-command:hover{color:var(--accent);border-color:var(--accent)}.icon-command:disabled{opacity:.35;cursor:not-allowed}.firmware-row{display:grid;grid-template-columns:34px 1fr 28px;padding:8px;gap:7px}.sequence-number{display:grid;place-items:center;width:28px;height:28px;border-radius:4px;background:var(--bg);font-family:var(--font-mono);font-weight:600}.firmware-fields{display:grid;grid-template-columns:minmax(120px,1.2fr) minmax(110px,1fr);gap:6px}.firmware-fields .file-name{grid-column:1/-1}.embedded-address{align-self:center;font-size:11px;color:var(--muted)}.row-actions{display:grid;gap:4px}.setting-row{display:grid;grid-template-columns:108px 1fr auto;align-items:center;gap:8px;margin-bottom:9px}.setting-row>span{font-size:12px;color:var(--muted);text-align:right}.setting-row em{font-size:10px;color:var(--muted);font-style:normal}.security-settings{margin:12px 0;padding:10px;border:1px solid var(--border);border-radius:5px;background:var(--bg)}.security-option{display:flex;align-items:flex-start;gap:7px;margin:7px 0;font-size:11px;line-height:1.45}.security-option input{margin-top:2px}.security-voltage{margin:9px 0 4px}.security-reason{margin:7px 0 0;color:var(--muted);font-size:10px;line-height:1.5}.deploy-actions{display:flex;flex-wrap:wrap;gap:7px;margin:14px 0}.output-title{display:flex;justify-content:space-between;padding:6px 9px;background:var(--bg);font-size:10px;color:var(--muted)}.trigger-log{margin:0;padding:10px;max-height:310px;overflow:auto;background:#16191d;color:#d9dee5;font:11px/1.55 var(--font-mono);white-space:pre}.trigger-log{margin-top:8px;border-radius:5px}.empty-state{padding:20px 8px;text-align:center;color:var(--dim);font-size:12px}@media(max-width:1100px){.offline-workspace{grid-template-columns:1fr 1.25fr}.settings-panel{grid-column:1/-1}}@media(max-width:760px){.status-strip{align-items:flex-start;flex-wrap:wrap}.status-actions{margin-left:0}.offline-workspace{grid-template-columns:1fr}.settings-panel{grid-column:auto}.firmware-fields{grid-template-columns:1fr}.firmware-fields .file-name{grid-column:auto}}
.step-heading{height:auto;min-height:44px;align-items:flex-start}.step-title{display:flex;gap:8px;min-width:0}.step-title>span{display:grid;place-items:center;flex:0 0 27px;height:27px;border-radius:5px;background:color-mix(in srgb,var(--accent) 13%,var(--bg));color:var(--accent);font:600 11px var(--font-mono)}.step-title h2{margin:0}.step-title small{display:block;margin-top:2px;color:var(--muted);font-size:9px;font-weight:400}.target-combobox{position:relative}.target-results{position:absolute;z-index:30;top:34px;left:0;right:0;max-height:260px;margin:4px 0;padding:4px;border:1px solid var(--accent);border-radius:5px;background:var(--surface);box-shadow:0 10px 24px rgba(0,0,0,.18)}.target-result.active{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 8%,var(--surface))}.selected-target{display:flex;align-items:center;justify-content:space-between;margin:8px 0 10px;padding:7px 9px;border-radius:5px;background:var(--bg);font-size:10px;color:var(--muted)}.selected-target b{color:var(--success);font-family:var(--font-mono)}.action-guide{margin:-7px 0 12px;color:var(--muted);font-size:10px;line-height:1.5}
.security-reason.erase-all-warning{padding:8px;border-left:3px solid var(--warn);background:color-mix(in srgb,var(--warn) 10%,var(--bg));color:var(--warn);font-size:11px}

.offline-layout{display:grid;grid-template-columns:320px minmax(0,1fr);gap:14px;align-items:stretch}.shared-device-panel{overflow:visible;padding:16px}.shared-controls{border:0;padding:0;margin:0;min-width:0}.shared-controls:disabled{opacity:.65}.section-title{font-size:14px;margin:0 0 16px}.field-title{font-size:12px;color:var(--muted);margin:14px 0 7px}.shared-device-panel .setting-row{grid-template-columns:1fr;gap:6px;margin-bottom:14px}.shared-device-panel .setting-row>span{text-align:left}.shared-device-panel .target-search{grid-template-columns:minmax(0,1fr) auto}.shared-device-panel .target-search .btn{padding:6px 9px}.programming-workspace{min-width:0;display:flex;flex-direction:column}.image-workspace{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:12px;padding-top:12px}.configuration-workspace{padding-top:12px}.firmware-panel{min-height:0}.panel-heading{height:auto;min-height:32px}.production-panel{margin-top:12px}.production-panel .shared-controls{display:grid;grid-template-columns:1fr 1fr;gap:0 18px}.production-panel .shared-controls>div{grid-column:1/-1}.production-panel .security-settings{margin-bottom:0}.deployment-toolbar{padding:4px 16px 12px;border:1px solid var(--border);border-radius:6px;background:var(--surface);margin-top:12px}.run-workspace{display:grid;gap:12px;flex:1;min-height:140px;grid-auto-rows:minmax(0,1fr)}.run-workspace pre{max-height:320px;flex:1}.step-title>div{min-width:0}.shared-device-panel :deep(.isp-settings){padding:0;border:0;border-top:1px solid var(--border);border-radius:0;margin-top:18px}.shared-device-panel :deep(.isp-settings>label:not(.check)){grid-template-columns:1fr;gap:5px}.shared-device-panel :deep(.isp-settings legend){padding:0 7px 0 0}.shared-device-panel :deep(.isp-settings details){padding:0 10px;border:1px solid var(--border);border-radius:4px}.shared-device-panel :deep(.isp-settings p){margin:8px 0}.configuration-workspace :deep(.otp-workspace){min-height:500px}
@media(min-width:1600px){.offline-layout{grid-template-columns:350px minmax(0,1fr)}}
@media(max-width:900px){.offline-layout{grid-template-columns:260px minmax(0,1fr)}.production-panel .shared-controls{grid-template-columns:1fr}.firmware-fields{grid-template-columns:1fr}.firmware-fields .file-name{grid-column:auto}}
@media(max-width:650px){.offline-layout{grid-template-columns:1fr}.shared-device-panel .shared-controls{display:grid;grid-template-columns:1fr 1fr;column-gap:14px}.shared-device-panel .target-combobox,.shared-device-panel .selected-target,.shared-device-panel :deep(.isp-settings),.shared-device-panel .security-settings,.shared-device-panel .field-title{grid-column:1/-1}.workspace-tabs button{flex:1;padding:12px}.production-panel .setting-row{grid-template-columns:100px 1fr auto}}
.image-workspace{grid-template-columns:minmax(0,1fr)}
.image-actions{display:flex;gap:6px;flex-wrap:wrap}.firmware-panel .panel-heading{height:auto;min-height:34px;flex-wrap:wrap}
.run-workspace{margin-top:12px;min-width:0;grid-template-columns:minmax(0,1fr);align-items:stretch}.run-workspace .trigger-output{margin-top:0}.run-workspace .trigger-output{display:flex;flex-direction:column;min-width:0;min-height:0;background:#16191d}.run-workspace .output-title{min-height:28px;box-sizing:border-box;align-items:center}.run-workspace pre{min-height:100px;box-sizing:border-box}
.shared-device-panel>.section-title{display:flex;align-items:center;min-height:46px;margin:-16px -16px 16px;padding:0 16px;border-bottom:1px solid var(--border)}
.workspace-tabs{min-height:46px;box-sizing:border-box}.workspace-tabs button{padding:12px 18px}
.shared-device-panel .form-input,.shared-device-panel .form-select,.shared-device-panel .target-search .btn{min-height:36px;box-sizing:border-box}
.shared-device-panel :deep(.isp-settings input:not([type=checkbox]):not([type=radio])),.shared-device-panel :deep(.isp-settings select){min-height:36px;padding:7px 10px;box-sizing:border-box}
.shared-device-panel .target-results{top:100%;margin-top:5px}.shared-device-panel .target-search .btn{min-width:88px}
.production-panel .setting-row{grid-template-columns:1fr;align-items:start;gap:6px;margin-bottom:0}.production-panel .setting-row>span{text-align:left}
.production-panel .form-input{min-height:36px;box-sizing:border-box}.deployment-toolbar .deploy-actions{margin:10px 0 0}
.shared-device-panel .protocol-row,.shared-device-panel .clock-row{grid-column:1/-1}
.production-panel .script-name-row{grid-column:1/-1}
</style>
