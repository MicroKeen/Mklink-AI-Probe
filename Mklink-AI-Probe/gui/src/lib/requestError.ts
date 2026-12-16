import { language, tr } from '../composables/useLanguage'
import { explainFailure } from './errorGuidance'

const owners: Record<string, string> = { rtt: 'RTT View', superwatch: 'SuperWatch', systemview: 'RTOS Trace', vofa: 'VOFA+' }

function detailText(value: unknown): string {
  if (value instanceof Error) return value.message
  if (typeof value === 'number') return String(value)
  if (typeof value === 'string') return value.trim()
  if (Array.isArray(value)) return value.map(detailText).filter(Boolean).join(' / ')
  if (!value || typeof value !== 'object') return ''
  const data = value as Record<string, unknown>
  if (Array.isArray(data.busy)) {
    if (typeof data.hint === 'string' && language.value === 'zh' && /[\u4e00-\u9fff]/.test(data.hint)) return data.hint
    const readers = data.busy.filter((value): value is string => typeof value === 'string').map(value => owners[value] || value).join(' / ')
    if (readers) return tr(`${readers} 正在采集，请先在后台设置的“会话与采集”中停止对应采集。`, `${readers} is capturing. Stop acquisition under Backend settings → Sessions and captures.`)
  }
  if (data.reason === 'shared_clients_attached') {
    const clients = Array.isArray(data.clients) ? data.clients.map(c => c?.name).filter(Boolean).join(' / ') : ''
    return tr('其他窗口或应用仍在使用此下载器。请先确认它们的任务已经结束，再断开连接。', 'Other clients are using this probe. Check their jobs before disconnecting.') + (clients ? ' · ' + clients : '')
  }
  if (data.code === 'PROBE_BUSY' && typeof data.conflict_owner === 'string') {
    const owner = data.conflict_owner.split(':').pop() || ''
    if (owners[owner]) return tr(`请先停止 ${owners[owner]}，再启动此功能。`, `Stop ${owners[owner]} before starting this feature.`) + '【PROBE_BUSY】'
  }
  const message = detailText(data.message) || detailText(data.msg) || detailText(data.detail) || detailText(data.error)
    || detailText(data.validation) || detailText(data.conflict)
  const hint = detailText(data.hint)
  const field = Array.isArray(data.loc) ? data.loc.join('.') : detailText(data.field)
  const code = detailText(data.code ?? data.reason)
  const job = detailText(data.job_id ?? data.request_id)
  return [field, message, hint && !message.includes(hint) ? hint : '', code && !message.includes(code) ? code : '', job].filter(Boolean).join(' · ')
}

/** Status events, notifications and HTTP errors can carry the same failure. */
export function displayError(value: unknown): string {
  return value ? requestError(value, 0, '') : ''
}

/** Preserve server guidance, including validation fields and support codes. */
export function requestError(detail: unknown, status: number, operation: string): string {
  let message = detailText(detail)
  if (status < 400) status = 0
  let source = detail
  const runtime = message.match(/Runtime HTTP (\d{3}):\s*([\s\S]*)/)
  if (runtime) {
    status = Number(runtime[1])
    message = runtime[2].trim()
  }
  message = message.replace(/^Error: /, '')
  if (/^\{|^\[\s*\{/.test(message)) {
    try {
      source = JSON.parse(message)
      message = detailText(source)
    } catch { /* plain diagnostic */ }
  }
  if (/^HTTP \d{3}$/.test(message)) {
    status = Number(message.slice(5))
    message = ''
  }
  const explained = explainFailure(message, status)
  if (explained !== message) {
    const extra: string[] = []
    while (source && typeof source === 'object' && !(source instanceof Error)) {
      const data = source as Record<string, unknown>
      for (const field of [data.code, data.job_id, data.request_id]) {
        if ((typeof field === 'string' || typeof field === 'number') && !explained.includes(String(field))) extra.push(String(field))
      }
      source = data.detail
    }
    return [explained, ...extra].join(' · ')
  }
  if (operation.startsWith('/')) operation = ''
  const occupied = /\[WinError (32|33)\]/i.test(message)
  const denied = /\[WinError 5\]/i.test(message)
  if ((occupied || denied) && !/请|check|close/i.test(message)) {
    const hint = occupied
      ? tr('资源正被占用。请关闭占用该文件或端口的程序，或等待同步完成。', 'The resource is in use. Close the program using the file or port, or wait for synchronization.')
      : tr('访问被拒绝。请检查所示路径或端口的访问权限及只读状态。', 'Access denied. Check permissions and read-only attributes for the indicated path or port.')
    return [operation, hint, message].filter(Boolean).join(' · ')
  }
  if (message && !/^(?:[A-Z][A-Z_0-9.-]*|0[xX][\da-fA-F]+|-?\d+|HTTP \d+)$/.test(message)
    && (/[\u4e00-\u9fff]|【Code |【PROBE_BUSY】/.test(message) || language.value === 'en')) {
    if (runtime && !message.includes('HTTP ' + status)) return message + ' · HTTP ' + status
    return message
  }
  let hint: string
  if (message === 'FLASH_VERIFY_FAIL' || message === 'VERIFY_FAIL') {
    hint = tr('烧录校验失败。请核对器件型号、镜像起始地址与供电，并读取失败地址作对照。', 'Flash verification failed. Check the target, image address and power, then read back the failing address.')
  } else if (message === 'CONNECT_FAIL') {
    hint = tr('连接目标芯片失败。请核对供电和调试接线，尝试降低调试频率。', 'Target connection failed. Check power and wiring and try a lower debug clock.')
  } else if (message === 'PROBE_BUSY' || status === 409) {
    hint = tr('当前设备或任务状态不允许此操作。请刷新状态，核对所选设备及正在执行的任务。', 'The current device or job state conflicts with this operation. Refresh status and check the selected device and active jobs.')
  } else if (status === 401 || status === 403) {
    hint = tr('请求未获授权。请核对当前后台连接及访问权限。', 'Access denied. Check the backend connection and access permissions.')
  } else if (status === 404) {
    hint = tr('后台找不到请求的资源。请刷新列表并核对文件或设备。', 'Resource not found. Refresh the list and check the file or device.')
  } else if (status === 400 || status === 422) {
    hint = tr('后台未接受输入。请检查所选项目、地址及参数。', 'The backend rejected the input. Check the selection, address and parameters.')
  } else if (status === 408 || status === 504) {
    hint = tr('等待后台响应超时。请先核对任务进度和设备状态，避免重复提交操作。', 'The backend timed out. Check job progress and device state before submitting again.')
  } else if (status === 503 || status === 502) {
    hint = tr('后台暂时不可用。请检查后台服务和网络连接，并核对正在执行的任务。', 'Check the backend service, network and active jobs.')
  } else {
    hint = tr('操作未完成。请在后台设置中查看诊断记录，反馈时附上以下信息。', 'The operation did not complete. Check Diagnostics under Backend settings and include the following information in your report.')
  }
  return [operation, hint, message, status ? 'HTTP ' + status : ''].filter(Boolean).join(' · ')
}
