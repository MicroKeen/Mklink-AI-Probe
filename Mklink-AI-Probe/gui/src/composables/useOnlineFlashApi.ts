import { requestError } from '../lib/requestError'
import { frontendFetch as fetch } from '../lib/frontendControl'
import type {
  CustomFlmRecord,
  FlmWorkspace,
  FlashAlgorithmRecord,
  FirmwareSourceStatus,
  ImageInspection,
  JobEvent,
  JobCreateResult,
  JobRequest,
  JobSnapshot,
  JobStreamError,
  JobStreamEvent,
  JobSubscription,
  PackCancelResult,
  PackEvent,
  PackOperationResponse,
  PackRemoveResult,
  PackStatus,
  PreviewPage,
  ProbeRecord,
  TargetRecord,
  TargetMemoryRegion,
  TargetSearchOptions,
  ReadMemoryRequest,
  SecurityCapability,
} from '../types/onlineFlash'
import { tr } from './useLanguage'
import { API_BASE } from '../lib/runtimeEndpoint'
import { selectDownloadProbe } from '../lib/downloadProbe'
import { notifyPacksChanged } from '../lib/targetSelection'
const ONLINE_FLASH_BASE = '/api/online-flash'
const TERMINAL_STATES = new Set(['succeeded', 'failed', 'stopped'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}


function errorDetail(payload: unknown): unknown {
  if (isRecord(payload) && Object.prototype.hasOwnProperty.call(payload, 'detail')) {
    return payload.detail
  }
  return payload
}

function stringField(value: unknown, field: string): string | null {
  if (!isRecord(value) || typeof value[field] !== 'string') return null
  return value[field]
}

const flashHints: Record<string, [string, string]> = {
  TARGET_NOT_SUPPORTED: ['暂不支持所选芯片。请核对完整型号和已安装的芯片支持包。', 'Check the exact chip model and installed device pack.'],
  PACK_INDEX_UNAVAILABLE: ['无法读取芯片支持包目录。请检查网络连接，再刷新目录。', 'Check network access and refresh the device pack index.'],
  PACK_NOT_FOUND: ['找不到匹配的芯片支持包。请核对芯片型号和支持包版本。', 'Check the chip model and device pack version.'],
  PACK_DOWNLOAD_FAIL: ['芯片支持包下载失败。请检查网络和可用磁盘空间。', 'Check network access and free disk space for the device pack.'],
  PACK_INTEGRITY_ERROR: ['芯片支持包校验未通过。请重新获取完整的支持包。', 'Pack verification failed. Download a complete copy.'],
  FILE_NOT_FOUND: ['找不到固件文件。请检查路径并重新选择文件。', 'Check the firmware path and select the file again.'],
  FILE_FORMAT_ERROR: ['无法识别固件格式。请核对文件类型和内容是否完整。', 'Check firmware format and file integrity.'],
  BIN_ADDRESS_MISSING: ['BIN 文件没有地址信息。请按工程配置填写烧录起始地址。', 'Enter the BIN start address from your project settings.'],
  IMAGE_OUT_OF_RANGE: ['固件超出芯片存储范围。请核对型号、起始地址和固件大小。', 'Check chip model, start address and image size.'],
  TARGET_LOCKED: ['芯片已受保护。请先确认保护状态，解除保护可能清除芯片内容。', 'Check target protection. Unlocking may erase data.'],
  SECURITY_NOT_SUPPORTED: ['当前芯片或下载算法不支持此保护操作。请核对型号和算法。', 'Check the chip and algorithm support for this protection operation.'],
  UNLOCK_FAIL: ['未能确认已解除保护。请核对芯片保护状态，勿重复操作。', 'Verify the actual protection state before another unlock.'],
  LOCK_FAIL: ['未能确认已设置保护。请核对芯片保护状态，勿重复操作。', 'Verify the actual protection state before another lock.'],
  ERASE_FAIL: ['擦除未正常完成。请先核对已擦除的范围、供电和保护状态。', 'Check the affected sectors, power and protection state before another erase.'],
  PROGRAM_FAIL: ['烧录未正常完成。部分数据可能已经写入，请先核对失败地址和芯片内容。', 'Programming may be partial. Check the failing address and read back the target.'],
  VERIFY_FAIL: ['烧录校验失败。请核对固件、起始地址和失败位置的实际数据。', 'Check the image, start address and readback at the failing address.'],
  RESET_FAIL: ['未能确认芯片复位成功。请先检查程序运行状态和复位接线。', 'Check program state and reset wiring before another reset.'],
  USER_ABORT: ['操作已中止。请核对任务记录和已执行的步骤。', 'Operation aborted. Check the job history for completed steps.'],
}

function errorMessage(detail: unknown): string {
  if (isRecord(detail)) {
    const message = stringField(detail, 'message')
    const code = stringField(detail, 'code')
    const hint = code && Object.hasOwn(flashHints, code) ? flashHints[code] : null
    if (hint) return [tr(...hint), message, stringField(detail, 'hint')].filter(Boolean).join(' ')
    if (code === 'CONNECT_FAIL') {
      if (message && /no\s+ack/i.test(message)) return tr(
        '连接目标芯片失败：SWD/JTAG 未收到芯片应答（No ACK）。请确认目标板已连接并供电，检查 SWD/JTAG 接线；必要时降低调试频率后重试。',
        'Target connection failed: no SWD/JTAG acknowledgement (No ACK). Check that the target board is connected and powered, check SWD/JTAG wiring, and try a lower debug clock if needed.',
      )
      return `${tr('连接目标芯片失败', 'Target connection failed')}${message ? `: ${message}` : ''}`
    }
    if (code === 'PROBE_BUSY') return `${tr(
      '下载器被占用，请先结束占用它的调试或下载任务后重试。',
      'The probe is busy. End the debug or download task using it, then retry.',
    )}${message ? ` ${message}` : ''}`
    if (code === 'MKLINK_DAP_NOT_FOUND') return tr(
      '未找到所选下载器，请检查 USB 连接并刷新设备列表。',
      'The selected probe was not found. Check its USB connection and refresh the device list.',
    )
  }
  return ''
}

export class OnlineFlashApiError extends Error {
  readonly status: number
  readonly code: string | null
  readonly owner: string | null
  readonly resource: string | null
  readonly detail: unknown
  readonly notStarted: boolean

  constructor(status: number, fallback: string, payload: unknown, notStarted = false) {
    const detail = errorDetail(payload)
    const readable = errorMessage(detail)
    super(requestError(readable || detail || (status ? '' : fallback), status, 'Online Flash'))
    this.name = 'OnlineFlashApiError'
    this.status = status
    this.code = stringField(detail, 'code')
    this.owner = stringField(detail, 'owner')
    this.resource = stringField(detail, 'resource')
    this.detail = detail
    this.notStarted = notStarted
  }
}

async function request<T>(path: string, options: RequestInit = {}, base = ONLINE_FLASH_BASE): Promise<T> {
  const isMultipart = options.body instanceof FormData
  const headers = new Headers(options.headers)
  if (!isMultipart && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const response = await fetch(`${API_BASE}${base}${path}`, {
    ...options,
    headers,
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new OnlineFlashApiError(response.status, response.statusText, payload,
      response.headers.get('X-MKLink-Submission') === 'not-started')
  }
  return response.json() as Promise<T>
}

async function binaryRequest(path: string, options: RequestInit = {}): Promise<Blob> {
  const headers = new Headers(options.headers)
  if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(`${API_BASE}${ONLINE_FLASH_BASE}${path}`, { ...options, headers })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new OnlineFlashApiError(response.status, response.statusText, payload)
  }
  return response.blob()
}

async function binaryStreamRequest(
  path: string,
  options: RequestInit,
  onProgress: (received: number) => void,
): Promise<Blob> {
  const headers = new Headers(options.headers)
  if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(`${API_BASE}${ONLINE_FLASH_BASE}${path}`, { ...options, headers })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new OnlineFlashApiError(response.status, response.statusText, payload)
  }
  if (!response.body) return response.blob()
  const reader = response.body.getReader()
  const chunks: Uint8Array[] = []
  let received = 0
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    chunks.push(value)
    received += value.byteLength
    onProgress(received)
  }
  return new Blob(
    chunks.map(chunk => chunk.slice().buffer as ArrayBuffer),
    { type: response.headers.get('Content-Type') || 'application/octet-stream' },
  )
}

async function packOperationRequest(
  path: string,
  options: RequestInit,
  onEvent?: (event: PackEvent) => void,
): Promise<PackOperationResponse> {
  const isMultipart = options.body instanceof FormData
  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/x-ndjson')
  if (!isMultipart && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(`${API_BASE}${ONLINE_FLASH_BASE}${path}`, { ...options, headers })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new OnlineFlashApiError(response.status, response.statusText, payload)
  }

  if (!response.headers.get('Content-Type')?.toLowerCase().includes('application/x-ndjson')) {
    const legacy = await response.json() as PackOperationResponse
    for (const event of legacy.events || []) onEvent?.(event)
    return legacy
  }
  if (!response.body) throw new Error(tr('Pack 操作未返回进度数据流', 'Pack operation did not return a progress stream'))

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const events: PackEvent[] = []
  let result: PackOperationResponse['result'] | null = null
  let buffer = ''

  const consume = (line: string) => {
    if (!line.trim()) return
    const message = JSON.parse(line) as Record<string, unknown>
    if (message.type === 'event' && isRecord(message.event)) {
      const event = message.event as unknown as PackEvent
      if (events.length >= 128) events.shift()
      events.push(event)
      onEvent?.(event)
      return
    }
    if (message.type === 'result' && isRecord(message.result)) {
      result = message.result as unknown as PackOperationResponse['result']
      return
    }
    if (message.type === 'error') {
      const status = typeof message.status === 'number' ? message.status : 500
      throw new OnlineFlashApiError(status, `HTTP ${status}`, { detail: message.detail })
    }
    throw new Error(tr('Pack 操作返回了无效的进度消息', 'Pack operation returned an invalid progress message'))
  }

  try {
    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      let newline = buffer.indexOf('\n')
      while (newline >= 0) {
        consume(buffer.slice(0, newline))
        buffer = buffer.slice(newline + 1)
        newline = buffer.indexOf('\n')
      }
      if (done) break
    }
    consume(buffer)
  } catch (error) {
    await reader.cancel().catch(() => undefined)
    throw error
  }
  if (result === null) throw new Error(tr('Pack 操作在返回结果前中断', 'Pack operation ended before returning a result'))
  return { result, events }
}

function encoded(value: string): string {
  return encodeURIComponent(value)
}

export function useOnlineFlashApi() {
  function listProbes(): Promise<ProbeRecord[]> {
    return request('/probes')
  }

  function searchTargets(query = '', options: TargetSearchOptions = {}, signal?: AbortSignal): Promise<TargetRecord[]> {
    const params = new URLSearchParams({ q: query })
    if (options.includeOptionProfiles) params.set('include_option_profiles', 'true')
    if (options.vendor !== undefined) params.set('vendor', options.vendor)
    if (options.installed !== undefined) params.set('installed', String(options.installed))
    if (options.limit !== undefined) params.set('limit', String(options.limit))
    return request(`/targets?${params.toString()}`, { signal })
  }

  function getTargetMemoryMap(partNumber: string, algorithmId = '', algorithmIds: string[] = [], board?: string): Promise<TargetMemoryRegion[]> {
    const params = new URLSearchParams()
    if (board) params.set('board', board)
    if (algorithmId) params.set('algorithm_id', algorithmId)
    for (const id of algorithmIds) params.append('algorithm_ids', id)
    const query = params.size ? `?${params}` : ''
    return request(`/targets/${encoded(partNumber)}/memory-map${query}`)
  }

  function getTargetSecurity(partNumber: string): Promise<SecurityCapability> {
    return request(`/targets/${encoded(partNumber)}/security`)
  }

  function listTargetAlgorithms(partNumber: string, board?: string): Promise<FlashAlgorithmRecord[]> {
    const query = board ? `?${new URLSearchParams({ board })}` : ''
    return request(`/targets/${encoded(partNumber)}/algorithms${query}`)
  }

  function getPackStatus(): Promise<PackStatus> {
    return request('/packs/status')
  }

  function updatePackIndex(onEvent?: (event: PackEvent) => void): Promise<PackOperationResponse> {
    return packOperationRequest('/packs/index/update', { method: 'POST' }, onEvent).then(result => { notifyPacksChanged(); return result })
  }

  function installPack(partNumber: string, onEvent?: (event: PackEvent) => void): Promise<PackOperationResponse> {
    return packOperationRequest('/packs/install', {
      method: 'POST',
      body: JSON.stringify({ part_number: partNumber }),
    }, onEvent).then(result => { notifyPacksChanged(); return result })
  }

  function importPack(file: File, onEvent?: (event: PackEvent) => void): Promise<PackOperationResponse> {
    const body = new FormData()
    body.append('file', file)
    return packOperationRequest('/packs/import', { method: 'POST', body }, onEvent).then(result => { notifyPacksChanged(); return result })
  }

  function cancelPackOperation(): Promise<PackCancelResult> {
    return request('/packs/cancel', { method: 'POST' })
  }

  function removePack(packId: string, version: string): Promise<PackRemoveResult> {
    return request<PackRemoveResult>(`/packs/${encoded(packId)}/${encoded(version)}`, { method: 'DELETE' }).then(result => { notifyPacksChanged(); return result })
  }

  function listCustomFlms(partNumber: string): Promise<CustomFlmRecord[]> {
    return request(`/algorithms?part_number=${encoded(partNumber)}`)
  }

  function addCustomFlm(file: File, partNumber: string, workspace?: FlmWorkspace): Promise<CustomFlmRecord> {
    const body = new FormData()
    body.append('file', file)
    body.append('part_number', partNumber)
    if (workspace) {
      body.append('ram_start', workspace.ram_start)
      body.append('ram_size', workspace.ram_size)
    }
    return request('/algorithms', { method: 'POST', body })
  }

  function removeCustomFlm(algorithmId: string, partNumber: string): Promise<{ status: 'removed' }> {
    return request(`/algorithms/${encoded(algorithmId)}?part_number=${encoded(partNumber)}`, {
      method: 'DELETE',
    })
  }

  function inspectImage(
    file: File,
    partNumber: string,
    baseAddress?: number | string | null,
    signal?: AbortSignal,
    capturedFromTarget = false,
    algorithmId = '',
    algorithmIds: string[] = [],
    board?: string,
  ): Promise<ImageInspection> {
    const body = new FormData()
    body.append('file', file)
    body.append('part_number', partNumber)
    if (board) body.append('board', board)
    if (baseAddress !== undefined && baseAddress !== null) {
      body.append('base_address', String(baseAddress))
    }
    if (capturedFromTarget) body.append('captured_from_target', 'true')
    if (algorithmId) body.append('algorithm_id', algorithmId)
    for (const id of algorithmIds) body.append('algorithm_ids', id)
    return request('/images/inspect', { method: 'POST', body, signal })
  }

  function inspectImagePath(
    path: string,
    partNumber: string,
    baseAddress?: number | string | null,
    signal?: AbortSignal,
    algorithmId = '',
    algorithmIds: string[] = [],
    board?: string,
  ): Promise<ImageInspection> {
    return request('/images/inspect-path', {
      method: 'POST',
      body: JSON.stringify({
        path,
        ...(board ? { board } : {}),
        part_number: partNumber,
        algorithm_id: algorithmId || null,
        algorithm_ids: algorithmIds,
        base_address: baseAddress === undefined || baseAddress === null ? null : String(baseAddress),
      }),
      signal,
    })
  }

  function getImageSourceStatus(path: string, signal?: AbortSignal): Promise<FirmwareSourceStatus> {
    return request(`/images/source-status?path=${encoded(path)}`, { signal })
  }

  function previewImage(
    imageId: string,
    offset = 0,
    length = 4096,
    signal?: AbortSignal,
  ): Promise<PreviewPage> {
    const params = new URLSearchParams({ offset: String(offset), length: String(length) })
    return request(`/images/${encoded(imageId)}/preview?${params.toString()}`, { signal })
  }

  async function readMemory(payload: ReadMemoryRequest): Promise<Blob> {
    const headers = await selectDownloadProbe(payload.probe_id, true)
    return binaryRequest('/memory/read', {
      method: 'POST', headers,
      body: JSON.stringify(payload),
    })
  }

  async function readMemoryStream(payload: ReadMemoryRequest, onProgress: (received: number) => void): Promise<Blob> {
    const headers = await selectDownloadProbe(payload.probe_id, true)
    return binaryStreamRequest('/memory/read-stream', {
      method: 'POST', headers,
      body: JSON.stringify(payload),
    }, onProgress)
  }

  async function createJob(job: JobRequest, requestId: string = crypto.randomUUID(), isCurrent = () => true): Promise<JobCreateResult> {
    try {
      let identityHeaders = {}
      try { if (job.probe_id) identityHeaders = await selectDownloadProbe(job.probe_id, true) }
      catch (error) { throw new OnlineFlashApiError(409, String(error), { detail: String(error) }, true) }
      if (!isCurrent()) throw new OnlineFlashApiError(409, 'Download selection changed', { detail: 'Download selection changed' }, true)
      return await request('/jobs', { method: 'POST', body: JSON.stringify(job),
        headers: { ...identityHeaders, 'X-MKLink-Request-Id': requestId } })
    } catch (error) {
      if (error instanceof Error) {
        error.message += `; request_id=${requestId}`
        throw error
      }
      throw new Error(`${String(error)}; request_id=${requestId}`)
    }
  }

  function getActiveJob(): Promise<JobSnapshot | null> {
    return request('/jobs/active')
  }

  async function retainedJob(requestId: string) {
    const payload = await request<{ jobs: Array<{
      request_id: string; action: string; state: string; online_job_id?: string;
      result: { job?: JobSnapshot; acquisition?: { errors: string[] } } | null; error: string | null;
    }> }>('/jobs/', {}, '/api/runtime')
    const job = payload.jobs.find(item => item.request_id === requestId && item.action === 'online_flash')
    return job ?? null
  }

  function getJob(jobId: string): Promise<JobSnapshot> {
    return request(`/jobs/${encoded(jobId)}`)
  }

  function stopJob(jobId: string): Promise<JobSnapshot> {
    return request(`/jobs/${encoded(jobId)}/stop`, { method: 'POST' })
  }

  function subscribeJob(
    jobId: string,
    afterSequence: number,
    onEvent: (event: JobStreamEvent) => void,
    onError?: (error: JobStreamError) => void,
  ): JobSubscription {
    const params = new URLSearchParams({ after: String(afterSequence) })
    const source = new EventSource(
      `${API_BASE}${ONLINE_FLASH_BASE}/jobs/${encoded(jobId)}/events?${params.toString()}`,
    )
    let lastSequence = afterSequence
    let closed = false
    const close = () => {
      if (closed) return
      closed = true
      source.close()
    }
    const reportError = (error: JobStreamError) => {
      if (onError) onError(error)
      else onEvent(error)
    }
    const receive = (event: Event) => {
      if (closed) return
      if (!(event instanceof MessageEvent) || typeof event.data !== 'string') {
        close()
        reportError({ code: 'STREAM_ERROR', message: 'Event stream connection failed' })
        return
      }
      let parsed: JobStreamEvent
      try {
        parsed = JSON.parse(event.data) as JobStreamEvent
      } catch {
        const error: JobStreamError = {
          code: 'STREAM_PARSE_ERROR',
          message: 'Event stream returned invalid JSON',
        }
        close()
        reportError(error)
        return
      }
      if (isRecord(parsed) && typeof parsed.sequence === 'number') {
        const jobEvent = parsed as JobEvent
        if (jobEvent.sequence <= lastSequence) return
        lastSequence = jobEvent.sequence
        if (event.type === 'error' || (jobEvent.state && TERMINAL_STATES.has(jobEvent.state))) {
          try {
            onEvent(jobEvent)
          } finally {
            close()
          }
          return
        }
        onEvent(jobEvent)
        return
      }
      if (event.type === 'error') {
        try {
          onEvent(parsed)
        } finally {
          close()
        }
        return
      }
      onEvent(parsed)
    }
    for (const eventName of ['state', 'progress', 'log', 'error']) {
      source.addEventListener(eventName, receive)
    }
    return { close }
  }

  return {
    listProbes,
    searchTargets,
    listTargetAlgorithms,
    getTargetMemoryMap,
    getTargetSecurity,
    getPackStatus,
    updatePackIndex,
    installPack,
    importPack,
    cancelPackOperation,
    removePack,
    listCustomFlms,
    addCustomFlm,
    removeCustomFlm,
    inspectImage,
    inspectImagePath,
    getImageSourceStatus,
    previewImage,
    readMemory,
    readMemoryStream,
    createJob,
    getActiveJob,
    retainedJob,
    getJob,
    stopJob,
    subscribeJob,
  }
}
