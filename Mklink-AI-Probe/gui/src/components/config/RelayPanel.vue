<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { API_BASE } from '../../lib/runtimeEndpoint'
import { tr } from '../../composables/useLanguage'
import { LogOut, UserRound } from '@lucide/vue'
import { OFFICIAL_RELAY, relayError, relayRequest, transportLabel, validServer, type Action, type RelayState } from './relay'
import RelayDashboard from './RelayDashboard.vue'
import RelayHealthPanel from './RelayHealthPanel.vue'
import RelayPairing from './RelayPairing.vue'
import RelayUsage from './RelayUsage.vue'

const props = defineProps<{ probeLabel?: string }>()
const emit = defineEmits<{ 'session-change': [inProgress: boolean]; approved: [active: boolean] }>()

const state = ref<RelayState>()
// Background WebViews can suspend polling for longer than the viewer lease.
watch(() => state.value?.phase === 'active' && state.value.session_id, (sid, _, cleanup) => {
  if (!sid || !/^[a-f0-9]{32}$/.test(sid)) return
  const url = new URL(`${API_BASE}/_runtime/relay/presence/${sid}`, window.location.href)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  let stopped = false
  let retry: ReturnType<typeof setTimeout> | undefined
  let socket: WebSocket | undefined
  function maintainPresence() {
    if (stopped) return
    socket = new WebSocket(url)
    socket.onclose = () => {
      if (!stopped) retry = setTimeout(maintainPresence, 2000)
    }
  }
  maintainPresence()
  cleanup(() => {
    stopped = true
    clearTimeout(retry)
    socket?.close()
  })
})
const signingUp = ref(false)
const server = ref(OFFICIAL_RELAY)
const customServer = ref(false)
const email = ref('')
const password = ref('')
const activation = ref('')
const verification = ref('')
const approving = ref(false)
const action = ref<Action>()
const error = ref('')
const offline = ref(false)
const now = ref(performance.now())
const deadline = ref(0)
const signedIn = computed(() => !!state.value && state.value.phase !== 'signed_out')
const remaining = computed(() => Math.max(0, Math.ceil((deadline.value - now.value) / 1000)))
const isControl = computed(() => state.value?.streams?.length === 1 && state.value.streams[0] === 'control')
const reporting = computed(() => state.value?.phase === 'active')
const transport = computed(() => transportLabel(state.value?.transport))
const readyForControl = computed(() => {
  const session = state.value
  return isControl.value && !session?.health?.recovering && remaining.value > 0 && !!session?.session_id && !busy.value
    && (session.transport === 'lan' || session.transport === 'relay' && !session.lan_only)
})
const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value))
const busy = computed(() => !!action.value)
const canApprove = computed(() => {
  const session = state.value
  return !approving.value && !busy.value && !offline.value && remaining.value > 0
    && session?.phase === 'pending' && session.role === 'site' && !!session.peer && !!session.session_id
    && isControl.value && /^\d{6}$/.test(verification.value)
})
const message = computed(() => error.value || (state.value?.error === 'disconnected' ? state.value.interruption : '') || state.value?.error)
const messageRole = computed(() => message.value === 'ended' || message.value === 'stopped' ? 'status' : 'alert')
let timer: number | undefined
let request: AbortController | undefined
let disposed = false

function setState(next: RelayState) {
  const prior = state.value
  if ((!prior || next.phase === 'signed_out' && prior.phase !== next.phase) && next.server) {
    server.value = next.server
    customServer.value = server.value !== OFFICIAL_RELAY
  }
  const changed = !prior || prior.session_id !== next.session_id || prior.email !== next.email
    || prior.peer !== next.peer || prior.role !== next.role || prior.lan_only !== next.lan_only
    || prior.streams?.join() !== next.streams?.join()
  if (changed || prior?.phase !== next.phase) {
    password.value = activation.value = verification.value = ''
    approving.value = false
    if (next.phase !== 'signed_out') signingUp.value = false
    if (next.phase === 'signed_out') email.value = ''
    if (next.phase === 'pending') error.value = ''
  }
  const active = next.phase === 'active'
  const limit = active ? 3600 : 300
  const seconds = next.remaining_seconds ?? 0
  now.value = performance.now()
  const candidate = now.value + (Number.isFinite(seconds) ? Math.max(0, Math.min(limit, seconds)) : 0) * 1000
  // Polling must never extend an invitation or an active session.
  deadline.value = prior?.session_id === next.session_id && (prior?.phase === 'active') === active
    && !!next.session_id ? Math.min(deadline.value, candidate) : candidate
  state.value = next
  if (prior?.phase !== next.phase) emit('approved', active)
  offline.value = false
  if (prior?.phase !== next.phase) emit('session-change', !['idle', 'signed_out'].includes(next.phase))
}

function resetCredentials() {
  password.value = activation.value = error.value = ''
}

function switchServer() {
  customServer.value = !customServer.value
  server.value = customServer.value ? '' : OFFICIAL_RELAY
  resetCredentials()
}

function toggleRegistration() {
  signingUp.value = !signingUp.value
  resetCredentials()
}

function authenticate() {
  if (!validServer(server.value)) { error.value = 'invalid_server'; return }
  if (!emailValid.value) { error.value = 'invalid_email'; return }
  const code = activation.value.replace(/\s+/g, '')
  if (signingUp.value && !/^\d{8}$/.test(code)) { error.value = 'invalid_registration_format'; return }
  const length = Array.from(password.value).length
  if (length < 12 || length > 128 || !password.value.trim()) {
    error.value = 'weak_password'
    return
  }
  const body = {
    server: server.value.replace(/\/$/, ''), email: email.value, password: password.value,
    ...(signingUp.value ? { code } : {}),
  }
  password.value = activation.value = ''
  return transact(signingUp.value ? 'register' : 'login', body)
}

function share(lanOnly: boolean) {
  if (state.value?.phase !== 'idle' || offline.value || !props.probeLabel) return
  void transact('share', { streams: ['control'], ...(lanOnly ? { lan_only: true } : {}) })
}

function join(code: string) {
  if (state.value?.phase === 'idle' && !offline.value && /^\d{8}$/.test(code)) void transact('join', { code })
}

function approve() {
  if (canApprove.value && performance.now() < deadline.value) {
    void transact('approve', { verification: verification.value })
    verification.value = ''
  }
}

// Mutations supersede pending polls, including the final response of an old
// session. Unmounting stops the local heartbeat so unattended sessions expire.
async function transact(operation?: Action, payload: object = {}) {
  if (busy.value || disposed) return
  window.clearTimeout(timer)
  request?.abort()
  const current = new AbortController()
  request = current
  const timeout = window.setTimeout(() => current.abort(), operation ? 25000 : 5000)
  action.value = operation
  if (operation) error.value = ''
  let failed = false
  try {
    const next = await relayRequest<RelayState>(operation ?? 'state', current.signal, operation ? payload : undefined)
    if (request !== current || disposed) return
    setState(next)
    if (operation === 'approve' && next.phase === 'pending') approving.value = true
  } catch (cause) {
    if (request !== current || disposed) return
    failed = true
    if (operation) {
      error.value = cause instanceof Error ? cause.message : 'unavailable'
      verification.value = ''
    } else {
      offline.value = true
      now.value = performance.now()
    }
  } finally {
    window.clearTimeout(timeout)
    if (request === current && !disposed) {
      request = undefined
      action.value = undefined
      if (failed || signedIn.value) {
        const delay = failed ? (operation ? 0 : 2500) : (state.value?.phase === 'idle' ? 5000 : 500)
        timer = window.setTimeout(() => void transact(), delay)
      }
    }
  }
}

onMounted(() => void transact())
onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(timer)
  request?.abort()
})
</script>

<template>
  <div class="relay-panel" data-testid="relay-panel">
    <p v-if="offline" role="alert">{{ tr('本机服务暂时无法访问。正在重试，当前状态可能已过时。', 'Local service unavailable. Retrying. The displayed status may be out of date.') }}</p>
    <p v-else-if="message && signedIn" :role="messageRole">{{ relayError(message) }}</p>
    <p v-if="!state && !offline">{{ tr('正在读取本机状态…', 'Reading local status…') }}</p>
    <section v-else-if="state?.phase === 'signed_out'" class="card account">
      <header>
        <h3>{{ signingUp ? tr('注册协助账号', 'Create an account') : tr('登录远程协助', 'Sign in to remote assistance') }}</h3>
        <button type="button" class="btn" :disabled="busy" data-testid="relay-register" @click="toggleRegistration">
          {{ signingUp ? tr('已有账号，去登录', 'Back to sign-in') : tr('注册账号', 'Create account') }}
        </button>
      </header>
      <form autocomplete="off" novalidate @submit.prevent="authenticate" @input="error = ''">
        <label>{{ tr('邮箱', 'Email') }}
          <input v-model.trim="email" type="email" data-testid="relay-email" placeholder="name@example.com" required :disabled="busy" />
        </label>
        <label v-if="signingUp">{{ tr('注册码', 'Registration code') }}
          <input v-model.trim="activation" data-testid="relay-activation" aria-describedby="relay-registration-help" inputmode="numeric" :placeholder="tr('8 位数字', '8 digits')" required :disabled="busy" />
          <span id="relay-registration-help" data-testid="relay-registration-help" class="meta">
            {{ tr('请向管理员提供上述邮箱，获取一次性注册码。签发后 10 分钟内有效。', 'Ask your administrator for a single-use code for this email address. It expires in 10 minutes.') }}
          </span>
        </label>
        <label>{{ signingUp ? tr('设置密码', 'Create password') : tr('密码', 'Password') }}
          <input v-model="password" data-testid="relay-password" type="password" autocomplete="off" :placeholder="tr('12 至 128 个字符', '12 to 128 characters')" required :disabled="busy" />
        </label>
        <div class="row server">
          <span>{{ customServer ? tr('自定义服务', 'Custom service') : tr('MKLink 官方服务', 'Official MKLink service') }}</span>
          <button class="link" type="button" data-testid="relay-custom-server" :disabled="busy" :aria-pressed="customServer" @click="switchServer">
            {{ customServer ? tr('恢复官方服务', 'Use official service') : tr('自定义地址', 'Custom address') }}
          </button>
        </div>
        <label v-if="customServer">{{ tr('服务地址', 'Service address') }}
          <input v-model.trim="server" type="url" data-testid="relay-server" placeholder="https://relay.example.com" required :disabled="busy" @input="resetCredentials" />
        </label>
        <p v-if="message && !offline" :role="messageRole">{{ relayError(message, signingUp) }}</p>
        <button class="btn btn-primary" data-testid="relay-submit" :disabled="busy">
          {{ busy ? tr('处理中…', 'Working…') : signingUp ? tr('注册并登录', 'Register and sign in') : tr('登录', 'Sign in') }}
        </button>
      </form>
      <p>{{ tr('现场和工程师请在同一服务使用不同账号。', 'Use separate accounts on the same service.') }}
        <span v-if="customServer" class="warning">{{ tr('输入密码前请确认地址可信。', 'Check that the address is trusted before entering your password.') }}</span>
      </p>
    </section>

    <template v-else-if="state">
      <header class="identity">
        <div class="row">
          <UserRound :size="16" aria-hidden="true" />
          <strong>{{ state.email }}</strong>
          <span>{{ state.server === OFFICIAL_RELAY ? tr('MKLink 官方服务', 'Official MKLink service') : state.server }}</span>
        </div>
        <button class="link row" data-testid="relay-logout" :disabled="busy" @click="transact('logout')">
          <LogOut :size="15" aria-hidden="true" />
          {{ state.phase === 'idle' ? tr('退出登录', 'Sign out') : tr('停止并退出登录', 'Stop and sign out') }}
        </button>
      </header>
      <RelayHealthPanel v-if="state.health && (state.phase === 'active' || state.health.events.length)" :health="state.health" :ended="state.phase === 'idle'" />
      <RelayPairing v-if="state.phase === 'idle' || state.phase === 'sharing'"
        :key="state.email + '@' + state.server" :state="state" :probe-label="probeLabel" :remaining="remaining"
        :busy="busy" :offline="offline" @share="share" @join="join" @stop="transact('stop')" />

      <section v-else class="card session" :data-phase="state.phase">
        <header>
          <h3 v-if="state.phase === 'waiting'">{{ tr('等待现场批准', 'Waiting for site approval') }}</h3>
          <h3 v-else-if="state.phase === 'pending'">{{ approving ? tr('已批准，正在连接…', 'Approved. Connecting…') : tr('请核对工程师身份', 'Verify the engineer') }}</h3>
          <h3 v-else>{{ state.role === 'site' ? tr('正在共享本机下载器', 'Sharing this probe') : tr('远程调试与烧录', 'Remote debugging and flashing') }}</h3>
          <button v-if="state.phase !== 'pending' || approving" class="btn stop" data-testid="relay-stop" :disabled="busy" @click="transact('stop')">{{ tr('停止协助', 'Stop session') }}</button>
          <button v-else class="btn stop" data-testid="relay-reject" :disabled="busy" @click="transact('reject')">{{ tr('拒绝连接', 'Decline') }}</button>
        </header>
        <div class="row meta">
          <strong v-if="transport" class="path" data-testid="relay-transport">{{ transport }}</strong>
          <span v-if="isControl && state.lan_only" data-testid="relay-lan-policy">{{ tr('仅局域网 · 不使用中继', 'LAN only · No relay') }}</span>
          <span v-if="state.peer">{{ tr('对方账号', 'Peer') }} <strong>{{ state.peer }}</strong></span>
          <span v-if="state.role === 'site' && probeLabel">{{ tr('下载器', 'Probe') }} <strong>{{ probeLabel }}</strong></span>
          <span v-if="state.remaining_seconds != null" data-testid="relay-remaining">{{ tr('剩余时间', 'Time left') }} {{ remaining }} s</span>
        </div>
        <p v-if="!isControl" role="alert">{{ tr('会话无效，请停止协助后重新连接。', 'Invalid session. Stop and reconnect.') }}</p>
        <p v-if="isControl && state.role === 'site' && state.phase === 'pending'" class="risk" data-testid="relay-risk">
          {{ tr('确认后，对方可以暂停、复位、读写内存、擦除和烧录芯片。请核对账号和下载器，停止协助不会撤销已执行的写入。', 'The engineer can halt or reset the target, read and write memory, erase and flash the chip. Check the account and probe. Stopping cannot undo writes.') }}
        </p>
        <template v-if="state.phase === 'waiting' && isControl && !offline && remaining > 0">
          <p>{{ tr('请通过电话等独立渠道，将以下 6 位核对码告知现场人员。', 'Tell the site this 6-digit verification code using a separate channel, such as a phone call.') }}</p>
          <output class="digits" data-testid="relay-pair-code">{{ state.verification }}</output>
        </template>
        <form v-else-if="state.phase === 'pending' && !approving" @submit.prevent="approve">
          <p>{{ tr('请通过电话等独立渠道向工程师索取核对码。输错将立即终止本次配对。', 'Ask the engineer for the code over a separate channel such as a phone call. An incorrect code ends pairing immediately.') }}</p>
          <div class="row confirm">
            <input v-model.trim="verification" data-testid="relay-verification" inputmode="numeric" autocomplete="off" pattern="[0-9]{6}" :aria-label="tr('工程师核对码', 'Engineer verification code')" :placeholder="tr('输入 6 位核对码', 'Enter 6-digit code')" required :disabled="busy" />
            <button class="btn btn-primary" data-testid="relay-approve" :disabled="!canApprove">
              {{ tr('允许连接', 'Allow connection') }}
            </button>
          </div>
        </form>
        <template v-else-if="reporting && state.role === 'engineer' && !offline && readyForControl">
          <RelayDashboard :key="state.session_id" :session-id="state.session_id" />
          <details v-if="state.session_id"><summary>{{ tr('查看会话 ID', 'Show session ID') }}</summary>
            <input data-testid="relay-session-id" readonly :value="state.session_id" @focus="($event.target as HTMLInputElement).select()" @click="($event.target as HTMLInputElement).select()" />
          </details>
          <p>{{ tr('本机 AI 调用', 'Your local AI can call') }} <code>remote_relay_connect()</code> {{ tr('即可识别当前会话，无需复制 ID。请勿提供密码或配对码。', 'to detect the active session. No ID needed. Keep passwords and pairing codes private.') }}</p>
        </template>
        <p>{{ tr('批准后可在本窗口切换页面。关闭所有协助窗口后，60 秒内将自动停止协助。', 'After approval you can change tabs in this window. Assistance ends after 60 seconds without a viewer.') }}</p>
      </section>

      <RelayUsage :key="state.email + '@' + state.server" :active="reporting" :session-id="state.session_id" :transport="state.transport" />
    </template>
  </div>
</template>

<style scoped>
.relay-panel, .card, form, label { display: grid; gap: 12px; min-width: 0; }
.relay-panel { grid-template-columns: minmax(0, 1fr); gap: 16px; overflow-wrap: anywhere; }
.card { align-content: start; padding: clamp(16px, 3vw, 26px); gap: 18px; border: 1px solid var(--border); border-radius: var(--radius-lg); background: var(--surface); }
h3, p { margin: 0; }
h3 { font-size: 19px; }
p, .meta { color: var(--muted); font-size: 13px; line-height: 1.55; }
strong { color: var(--fg); }
.account { width: min(100%, 490px); margin: 0 auto; }
header, .row, .row label { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
header { justify-content: space-between; }
.meta { column-gap: 24px; }
.identity { padding: 4px 0 16px; border-bottom: 1px solid var(--border); font-size: 13px; color: var(--muted); }
.identity .row { gap: 7px; }
.identity span { margin-left: 6px; }
.identity button.link { color: var(--muted); }
.identity button.link:hover { color: var(--accent); }
.server { justify-content: space-between; color: var(--muted); font-size: 13px; }
.link { background: none; border: 0; padding: 4px; color: var(--accent); font: inherit; cursor: pointer; }
.link:hover { text-decoration: underline; }
.path { color: var(--accent); background: color-mix(in srgb, var(--accent) 7%, transparent); border-radius: var(--radius); padding: 4px 10px; }
.risk { padding: 10px 12px; border-left: 3px solid var(--danger); background: color-mix(in srgb, var(--danger) 6%, transparent); color: var(--fg); }
label, .row label { gap: 6px; font-size: 13px; }
input { min-width: 0; width: 100%; padding: 9px 10px; font: 13px var(--font-mono); background: var(--bg); color: var(--fg); border: 1px solid var(--border); border-radius: var(--radius); }
input:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
.confirm input { flex: 1 1 190px; font-size: 20px; letter-spacing: .12em; }
.confirm input::placeholder { font: 14px var(--font-body); letter-spacing: normal; }
.confirm button { min-width: 24%; font-size: 15px; }
.confirm input, .confirm button { height: 46px; }
.digits { color: var(--accent); font: bold 28px var(--font-mono); letter-spacing: .14em; user-select: all; }
.stop, [role=alert] { color: var(--danger); }
.warning { color: var(--warn); }
[role=status] { color: var(--success); }
</style>
