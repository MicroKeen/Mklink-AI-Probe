import { tr } from '../../composables/useLanguage'
import { frontendFetch } from '../../lib/frontendControl'
import { API_BASE } from '../../lib/runtimeEndpoint'

export const OFFICIAL_RELAY = 'https://download.microkeenai.com'

export interface RelayHealth {
  path: '' | 'direct' | 'system_proxy'
  latency_ms: number | null
  heartbeat_age_s: number | null
  jobs?: { action: string; state: string }[]
  generation: number
  recovering: boolean
  remaining_s: number
  events: { at: number; reason: string; latency_ms: number | null; path: string; generation: number }[]
}

export interface RelayState {
  health?: RelayHealth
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
  error: string
  interruption?: 'control_lost' | 'lan_lost' | 'relay_lost'
}

export interface Counts { sent: number; received: number; attributed: number }
export interface Usage {
  today: Counts
  month: Counts
  sessions: (Counts & { id: string; role: 'site' | 'engineer'; started_at: number; ended_at: number | null })[]
}

export type Action = 'register' | 'login' | 'logout' | 'share' | 'join' | 'approve' | 'reject' | 'stop'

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

export function relayError(code: string, signingUp = false): string {
  switch (code) {
    case 'invalid_email': return tr('请填写有效邮箱。', 'Enter a valid email address.')
    case 'weak_password': return tr('密码需为 12 至 128 个字符，不能全是空格。', 'Use 12 to 128 characters, including at least one non-space character.')
    case 'invalid_registration_format': return tr('请输入 8 位数字注册码，保留开头的零。', 'Enter all 8 digits of the registration code, including leading zeros.')
    case 'invalid_code': return signingUp
      ? tr('注册码错误或已失效。请核对邮箱和注册码，或联系管理员重新签发。', 'Invalid or expired registration code. Check the email and code, or ask your administrator for a new code.')
      : tr('连接码错误或已过期，请向现场索取新的连接码。', 'Incorrect or expired connection code. Ask the site for a new code.')
    case 'email_taken': return tr('此邮箱已注册，请点击“已有账号，去登录”。', 'This email is already registered. Select “Back to sign-in”.')
    case 'account_disabled': return tr('账号已停用，请联系管理员。', 'This account is disabled. Contact your administrator.')
    case 'invalid_credentials': return tr('邮箱或密码错误。', 'Incorrect email or password.')
    case 'invalid_token': return tr('登录已过期，请重新登录。', 'Sign-in expired. Sign in again.')
    case 'rate_limited': return tr('操作过于频繁，请稍后重试。', 'Too many requests. Try again later.')
    case 'invalid_server': return tr('请输入中继服务的 HTTPS 地址，只需域名和可选端口。', 'Enter the relay HTTPS address with only a host and optional port.')
    case 'invalid_state': return tr('会话状态已改变，请检查后重试。', 'The session has changed. Check its status and try again.')
    case 'invalid_verification': return tr('核对码错误，本次配对终止。请重新发起。', 'Incorrect verification. Pairing ended. Start a new session.')
    case 'dns_unavailable': return tr('无法解析中继域名，请检查系统 DNS 和 TUN 是否正常。', 'Cannot resolve the relay host. Check system DNS and TUN.')
    case 'proxy_unavailable': return tr('中继域名解析失败，本机代理也无法连接。请检查代理和 TUN。', 'DNS failed and the local proxy could not connect. Check the proxy and TUN.')
    case 'source_unavailable': return tr('请先在配置页连接本机下载器，再开启共享。', 'Connect a local probe in Config before sharing.')
    case 'disconnected': return tr('协助连接已断开。如有未完成的设备操作，请先核对结果，再重新连接。', 'Connection lost. Check the result of any pending device operation before reconnecting.')
    case 'control_lost': return tr('与协助服务的连接已断开，局域网直连已停止。请先核对任务结果，再重新配对。', 'The assistance service disconnected, ending the LAN session. Verify pending jobs before pairing again.')
    case 'lan_lost': return tr('局域网直连已断开。请检查两端网络，核对任务结果后重新配对。', 'The LAN connection was lost. Check both networks and pending jobs before pairing again.')
    case 'resume_expired': return tr('重连超时，请重新配对并核对未完成的任务。', 'Reconnect timed out. Pair again and check pending jobs.')
    case 'resume_denied': return tr('原授权已失效，请重新配对。', 'The approval is no longer valid. Pair again.')
    case 'relay_lost': return tr('中继连接已断开。请检查网络，核对任务结果后重新配对。', 'The relay connection was lost. Check the network and pending jobs before pairing again.')
    case 'expired': return tr('连接已过期，请重新发起。', 'Connection expired. Start a new session.')
    case 'rejected': return tr('现场已拒绝本次连接。', 'The site declined this connection.')
    case 'capacity': return tr('中继服务连接已满，请稍后重试。', 'The relay is at capacity. Try again later.')
    case 'busy': return tr('已有会话或操作进行中。', 'A session or operation is already in progress.')
    case 'invalid_streams':
    case 'unsupported_control': return tr('无法建立调试连接，请检查两端和中继服务后重新配对。', 'Unable to start debugging. Check both devices and the relay, then pair again.')
    case 'lan_unavailable': return tr('局域网无法直连，本次未使用中继。请检查两端网络和防火墙，或请现场取消“仅局域网”后重新配对。', 'Direct LAN connection failed. No relay was used. Check both networks and firewalls, or ask the site to turn off LAN only and pair again.')
    case 'stopped': return tr('协助已停止。', 'Session stopped.')
    case 'ended': return tr('协助已结束。', 'Session ended.')
    default: return tr('暂时无法访问中继服务，请检查地址和网络。', 'Relay unavailable. Check the address and connection.')
  }
}

export function transportLabel(transport: RelayState['transport']) {
  switch (transport) {
    case 'lan': return tr('局域网直连', 'Direct LAN')
    case 'relay': return tr('云端中继', 'Cloud relay')
    case 'negotiating': return tr('正在选择连接路径…', 'Choosing a connection…')
    default: return ''
  }
}
