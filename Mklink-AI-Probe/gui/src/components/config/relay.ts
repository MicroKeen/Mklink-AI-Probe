import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { API_BASE } from '../../lib/runtimeEndpoint'

export const OFFICIAL_RELAY = 'https://download.microkeenai.com'

export interface RelaySample {
  ts: number
  status: { connected: boolean; model: string; mcu: string }
  rtt?: { running?: boolean; text: string; dropped: number }
  superwatch?: { running?: boolean; values: (number | null)[]; dropped: number }
}

export interface RelayState {
  server: string
  email: string
  phase: 'signed_out' | 'idle' | 'sharing' | 'waiting' | 'pending' | 'active'
  role: '' | 'site' | 'engineer'
  code: string
  peer: string
  verification: string
  expires_at: number
  remaining_seconds?: number
  transport?: '' | 'negotiating' | 'lan' | 'relay'
  lan_only?: boolean
  streams: string[]
  session_id: string
  sample: RelaySample | null
  error: string
}

export interface Counts { sent: number; received: number; attributed: number }
export interface Usage {
  today: Counts
  month: Counts
  sessions: (Counts & { id: string; role: 'site' | 'engineer'; started_at: number; ended_at: number | null })[]
}

export type Action = 'code' | 'register' | 'login' | 'logout' | 'share' | 'join' | 'approve' | 'reject' | 'stop'

export function validServer(input: string): boolean {
  if (input.length > 300 || !/^(?:https:\/\/[a-z0-9.-]+(?::\d+)?|http:\/\/127\.0\.0\.1:\d+)\/?$/i.test(input)) return false
  try {
    const url = new URL(input)
    return url.port !== '0' && url.hostname.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))
  } catch { return false }
}

// All credentials and data travel through the protected local runtime. Never
// use the address entered by the user as a browser request destination.
export async function relayRequest<T>(path: 'state' | 'usage' | 'endpoint' | Action, signal: AbortSignal, payload?: object): Promise<T> {
  const response = await frontendFetch(API_BASE + '/_runtime/relay/' + path, {
    signal, cache: 'no-store', redirect: 'error',
    ...(payload === undefined ? { method: 'GET' } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    }),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(typeof result?.detail === 'string' ? result.detail : 'unavailable')
  return result
}

export function relayError(code: string): string {
  switch (code) {
    case 'invalid_email': return tr('请填写有效邮箱。', 'Enter a valid email address.')
    case 'weak_password': return tr('密码长度应为 12 至 128 个字符。', 'Use 12 to 128 characters for your password.')
    case 'invalid_code': return tr('验证码或连接码错误，或已过期。请重新获取。', 'Incorrect or expired code. Request a new one.')
    case 'email_taken': return tr('此邮箱已注册，请登录。', 'This email is already registered. Sign in instead.')
    case 'invalid_credentials': return tr('邮箱或密码错误。', 'Incorrect email or password.')
    case 'invalid_token': return tr('登录已过期，请重新登录。', 'Sign-in expired. Sign in again.')
    case 'rate_limited': return tr('操作过于频繁，请稍后重试。', 'Too many requests. Try again later.')
    case 'mail_unavailable': return tr('邮件服务暂不可用，请联系管理员获取激活码。', 'Email is unavailable. Ask the administrator for an activation code.')
    case 'invalid_server': return tr('请输入中继服务的 HTTPS 地址，只需域名和可选端口。', 'Enter the relay HTTPS address with only a host and optional port.')
    case 'invalid_state': return tr('会话状态已改变，请检查后重试。', 'The session has changed. Check its status and try again.')
    case 'invalid_verification': return tr('核对码错误，本次配对终止。请重新发起。', 'Incorrect verification. Pairing ended. Start a new session.')
    case 'source_unavailable': return tr('现场请先连接探针并开启仪表盘采集。', 'Connect the site probe and start dashboard capture first.')
    case 'disconnected': return tr('协助连接已断开。如有未完成的设备操作，请先核对结果，再重新连接。', 'Connection lost. Check the result of any pending device operation before reconnecting.')
    case 'expired': return tr('连接已过期，请重新发起。', 'Connection expired. Start a new session.')
    case 'rejected': return tr('现场已拒绝本次连接。', 'The site declined this connection.')
    case 'capacity': return tr('中继服务连接已满，请稍后重试。', 'The relay is at capacity. Try again later.')
    case 'busy': return tr('已有会话或操作进行中。', 'A session or operation is already in progress.')
    case 'invalid_streams': return tr('所选数据源不可用，请重新选择。', 'One or more selected streams are unavailable.')
    case 'unsupported_control': return tr('调试与烧录需要新版服务和两端新版客户端。当前可重新发起只读协助。', 'Debugging and flashing require an updated server and clients on both ends. You can start a new read-only session.')
    case 'lan_unavailable': return tr('局域网无法直连，本次未使用中继。请检查两端网络和防火墙，或请现场取消“仅局域网”后重新配对。', 'Direct LAN connection failed. No relay was used. Check both networks and firewalls, or ask the site to turn off LAN only and pair again.')
    case 'stopped': return tr('协助已停止。', 'Session stopped.')
    case 'ended': return tr('协助已结束。', 'Session ended.')
    default: return tr('暂时无法访问中继服务，请检查地址和网络。', 'Relay unavailable. Check the address and connection.')
  }
}

export function accessMode(streams: string[]) {
  if (streams.length === 1 && streams[0] === 'control') return 'control'
  if (streams.includes('status') && streams.every(name => ['status', 'rtt', 'superwatch'].includes(name))) return 'preview'
  return 'unknown'
}

export function transportLabel(transport: RelayState['transport']) {
  switch (transport) {
    case 'lan': return tr('局域网直连', 'Direct LAN')
    case 'relay': return tr('云端中继', 'Cloud relay')
    case 'negotiating': return tr('正在选择连接路径…', 'Choosing a connection…')
    default: return ''
  }
}
