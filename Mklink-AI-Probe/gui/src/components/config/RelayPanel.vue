<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { tr } from '../../composables/useLanguage'
import { relayError, relayRequest, validServer, type Action, type RelayState } from './relay'
import RelayPreview from './RelayPreview.vue'
import RelayUsage from './RelayUsage.vue'

defineProps<{ probeLabel?: string }>()

const state = ref<RelayState>()
const signingUp = ref(false)
const server = ref('')
const email = ref('')
const password = ref('')
const activation = ref('')
const codeSent = ref(false)
const rtt = ref(false)
const superwatch = ref(false)
const joinCode = ref('')
const verification = ref('')
const approving = ref(false)
const action = ref<Action>()
const error = ref('')
const offline = ref(false)
const now = ref(Date.now())
const signedIn = computed(() => !!state.value && state.value.phase !== 'signed_out')
const remaining = computed(() => Math.max(0, Math.ceil((state.value?.expires_at || 0) - now.value / 1000)))
const reporting = computed(() => state.value?.phase === 'active')
const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value))
const busy = computed(() => !!action.value)
const message = computed(() => error.value || state.value?.error)
let timer: number | undefined
let request: AbortController | undefined
let disposed = false

function setState(next: RelayState) {
  const prior = state.value
  if (!prior && next.server) server.value = next.server
  if (prior?.phase !== next.phase || prior.session_id !== next.session_id || prior.email !== next.email) {
    password.value = activation.value = joinCode.value = verification.value = ''
    rtt.value = superwatch.value = codeSent.value = false
    approving.value = false
    if (next.phase !== 'signed_out') signingUp.value = false
    if (next.phase === 'signed_out') email.value = ''
    if (next.phase === 'pending') error.value = ''
  }
  state.value = next
  offline.value = false
  now.value = Date.now()
}

function toggleRegistration() {
  signingUp.value = !signingUp.value
  password.value = activation.value = error.value = ''
  codeSent.value = false
}

function authenticate(sendCode = false) {
  if (!validServer(server.value)) { error.value = 'invalid_server'; return }
  if (!emailValid.value) { error.value = 'invalid_email'; return }
  const identity = { server: server.value.replace(/\/$/, ''), email: email.value }
  if (sendCode) {
    codeSent.value = false
    return transact('code', identity)
  }
  if (Array.from(password.value).length < 12 || Array.from(password.value).length > 128) {
    error.value = 'weak_password'
    return
  }
  if (signingUp.value && !/^\d{8}$/.test(activation.value)) { error.value = 'invalid_code'; return }
  const body = { ...identity, password: password.value, ...(signingUp.value ? { code: activation.value } : {}) }
  password.value = activation.value = ''
  return transact(signingUp.value ? 'register' : 'login', body)
}

function share() {
  const streams = ['status']
  if (rtt.value) streams.push('rtt')
  if (superwatch.value) streams.push('superwatch')
  void transact('share', { streams })
}

function join() {
  if (/^\d{8}$/.test(joinCode.value)) void transact('join', { code: joinCode.value })
}

function approve() {
  if (!approving.value && !offline.value && remaining.value && /^\d{6}$/.test(verification.value)) {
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
    if (operation === 'code') codeSent.value = true
    if (operation === 'approve' && next.phase === 'pending') approving.value = true
  } catch (cause) {
    if (request !== current || disposed) return
    failed = true
    if (operation) {
      error.value = cause instanceof Error ? cause.message : 'unavailable'
      verification.value = ''
    } else {
      offline.value = true
      now.value = Date.now()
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
    <p v-else-if="message" :role="['ended', 'stopped'].includes(message) ? 'status' : 'alert'">{{ relayError(message) }}</p>
    <p v-if="!state && !offline">{{ tr('正在读取本机状态…', 'Reading local status…') }}</p>
    <section v-else-if="state?.phase === 'signed_out'" class="card account">
      <header>
        <h3>{{ signingUp ? tr('注册中继账号', 'Create a relay account') : tr('登录中继服务', 'Sign in to the relay') }}</h3>
        <button type="button" class="btn" :disabled="busy" data-testid="relay-register" @click="toggleRegistration">
          {{ signingUp ? tr('已有账号，去登录', 'Back to sign-in') : tr('注册账号', 'Create account') }}
        </button>
      </header>
      <form autocomplete="off" @submit.prevent="authenticate()">
        <label>{{ tr('中继服务地址', 'Relay address') }}
          <input v-model.trim="server" type="url" data-testid="relay-server" placeholder="https://relay.example.com" required :disabled="busy" @input="codeSent = false" />
        </label>
        <label>{{ tr('邮箱', 'Email') }}
          <input v-model.trim="email" type="email" data-testid="relay-email" placeholder="name@example.com" required :disabled="busy" @input="codeSent = false" />
        </label>
        <div v-if="signingUp" class="row activation">
          <label>{{ tr('邮箱验证码', 'Email verification code') }}
            <input v-model.trim="activation" data-testid="relay-activation" autocomplete="off" inputmode="numeric" pattern="[0-9]{8}" maxlength="8" :placeholder="tr('8 位数字', '8 digits')" required :disabled="busy" />
          </label>
          <button type="button" class="btn" data-testid="relay-code" :disabled="busy" @click="authenticate(true)">{{ tr('获取验证码', 'Send code') }}</button>
        </div>
        <p v-if="codeSent" role="status">{{ tr('已发送，请在 10 分钟内输入邮件中的验证码。', 'Email sent. Enter the code within 10 minutes.') }}</p>
        <label>{{ tr('密码', 'Password') }}
          <input v-model="password" data-testid="relay-password" type="password" autocomplete="off" :placeholder="tr('12 至 128 个字符', '12 to 128 characters')" required :disabled="busy" />
        </label>
        <button class="btn btn-primary" data-testid="relay-submit" :disabled="busy">
          {{ busy ? tr('处理中…', 'Working…') : signingUp ? tr('注册并登录', 'Register and sign in') : tr('登录', 'Sign in') }}
        </button>
      </form>
      <p>{{ tr('现场和工程师都需要注册。请核对服务地址，只登录受信任的中继。', 'Both parties need accounts. Check the address and sign in only to a trusted relay.') }}</p>
    </section>

    <template v-else-if="state">
      <header class="identity">
        <div><strong>{{ state.email }}</strong><p>{{ state.server }}</p></div>
        <button class="btn" data-testid="relay-logout" :disabled="busy" @click="transact('logout')">
          {{ state.phase === 'idle' ? tr('退出登录', 'Sign out') : tr('停止并退出登录', 'Stop and sign out') }}
        </button>
      </header>
      <div v-if="state.phase === 'idle'" class="roles">
        <section class="card">
          <h3>{{ tr('现场 · 分享下载器', 'Site · Share a probe') }}</h3>
          <p>{{ tr('请先连接下载器，在仪表盘中开启所需采集。', 'Connect the probe and start the required capture in the dashboard first.') }}</p>
          <strong>{{ probeLabel || tr('当前下载器', 'Current probe') }}</strong>
          <div class="row">
            <label><input type="checkbox" checked disabled />{{ tr('探针状态', 'Probe status') }}</label>
            <label><input v-model="rtt" type="checkbox" data-testid="relay-rtt" :disabled="busy" />RTT</label>
            <label><input v-model="superwatch" type="checkbox" data-testid="relay-superwatch" :disabled="busy" />SuperWatch</label>
          </div>
          <p v-if="rtt" class="warning">{{ tr('RTT 将分享现场原始日志，可能包含敏感信息。', 'RTT shares raw logs from the site, which may contain sensitive information.') }}</p>
          <button class="btn btn-primary" data-testid="relay-share" :disabled="busy || offline" @click="share">{{ tr('生成连接码', 'Generate connection code') }}</button>
        </section>
        <form class="card" @submit.prevent="join">
          <h3>{{ tr('工程师 · 加入协助', 'Engineer · Join a session') }}</h3>
          <p>{{ tr('向现场索取连接码。配对成功后可查看已授权的数据，无法控制桌面或烧录。', 'Ask the site for a connection code. Pairing allows read-only access to the selected streams, without desktop control or flashing.') }}</p>
          <label>{{ tr('现场连接码', 'Site connection code') }}
            <input v-model.trim="joinCode" data-testid="relay-join-code" autocomplete="off" inputmode="numeric" maxlength="8" pattern="[0-9]{8}" :placeholder="tr('8 位数字', '8 digits')" required :disabled="busy" />
          </label>
          <button class="btn btn-primary" data-testid="relay-join" :disabled="busy || offline || !/^\d{8}$/.test(joinCode)">{{ tr('申请加入', 'Request access') }}</button>
        </form>
      </div>

      <section v-else class="card session" :data-phase="state.phase">
        <header>
          <h3 v-if="state.phase === 'sharing'">{{ tr('等待工程师加入', 'Waiting for an engineer') }}</h3>
          <h3 v-else-if="state.phase === 'waiting'">{{ tr('等待现场批准', 'Waiting for site approval') }}</h3>
          <h3 v-else-if="state.phase === 'pending'">{{ approving ? tr('已批准，正在连接…', 'Approved. Connecting…') : tr('请核对工程师身份', 'Verify the engineer') }}</h3>
          <h3 v-else>{{ state.role === 'site' ? tr('正在只读分享', 'Sharing read-only data') : tr('远程只读监测', 'Remote read-only monitoring') }}</h3>
          <button v-if="state.phase !== 'pending' || approving" class="btn stop" data-testid="relay-stop" :disabled="busy" @click="transact('stop')">{{ tr('停止协助', 'Stop session') }}</button>
          <button v-else class="btn stop" data-testid="relay-reject" :disabled="busy" @click="transact('reject')">{{ tr('拒绝连接', 'Decline') }}</button>
        </header>
        <div class="row meta">
          <span v-if="state.peer">{{ tr('对方账号', 'Peer') }} <strong>{{ state.peer }}</strong></span>
          <span v-if="state.streams.length">{{ tr('授权范围', 'Access') }} <strong>{{ tr('探针状态', 'Probe status') }}{{ state.streams.includes('rtt') ? ' · RTT' : '' }}{{ state.streams.includes('superwatch') ? ' · SuperWatch' : '' }}</strong></span>
          <span v-if="state.expires_at">{{ tr('剩余时间', 'Time left') }} {{ remaining }} s</span>
        </div>
        <template v-if="state.phase === 'sharing'">
          <p>{{ tr('仅将此 8 位连接码告知可信工程师。连接码有效期 5 分钟。', 'Give this 8-digit code only to the intended engineer. It expires in 5 minutes.') }}</p>
          <output class="digits" data-testid="relay-share-code">{{ state.code }}</output>
        </template>
        <template v-else-if="state.phase === 'waiting'">
          <p>{{ tr('请通过电话等独立渠道，将以下 6 位核对码告知现场人员。', 'Tell the site this 6-digit verification code using a separate channel, such as a phone call.') }}</p>
          <output class="digits" data-testid="relay-pair-code">{{ state.verification }}</output>
        </template>
        <form v-else-if="state.phase === 'pending' && !approving" @submit.prevent="approve">
          <p>{{ tr('请通过电话等独立渠道向工程师索取核对码。输错将立即终止本次配对。', 'Ask the engineer for the code over a separate channel such as a phone call. An incorrect code ends pairing immediately.') }}</p>
          <label>{{ tr('工程师核对码', 'Engineer verification code') }}
            <input v-model.trim="verification" data-testid="relay-verification" inputmode="numeric" autocomplete="off" maxlength="6" pattern="[0-9]{6}" :placeholder="tr('6 位数字', '6 digits')" required :disabled="busy" />
          </label>
          <button class="btn btn-primary" data-testid="relay-approve" :disabled="busy || offline || !remaining || !/^\d{6}$/.test(verification)">{{ tr('核对并批准只读分享', 'Verify and grant read-only access') }}</button>
        </form>
        <template v-else-if="reporting && state.role === 'engineer'">
          <label v-if="state.session_id">{{ tr('会话 ID · 可供本机 MCP 工具读取', 'Session ID for local MCP tools') }}
            <input data-testid="relay-session-id" readonly :value="state.session_id" @focus="($event.target as HTMLInputElement).select()" @click="($event.target as HTMLInputElement).select()" />
          </label>
          <p>{{ tr('使用本机 AI 时，仅将会话 ID 交给', 'For local AI, pass only this session ID to') }} <code>remote_relay_snapshot</code>{{ tr('，请勿提供密码或配对码。', '. Keep passwords and pairing codes private.') }}</p>
          <RelayPreview v-if="!offline" :key="state.session_id" :sample="state.sample" :streams="state.streams" />
        </template>
        <p v-else-if="reporting && state.streams.includes('rtt')" class="warning">{{ tr('正在分享可能包含敏感信息的 RTT 日志原文。', 'Sharing raw RTT logs that may contain sensitive information.') }}</p>
        <p>{{ tr('请保持此面板打开。离开后若连续 60 秒无人查看，会话将自动停止。', 'Keep this panel open. Sessions end automatically after 60 seconds without a viewer.') }}</p>
      </section>

      <RelayUsage :key="state.email + '@' + state.server" :active="reporting" />
    </template>
  </div>
</template>

<style scoped>
.relay-panel, .card, form, label { display: grid; gap: 12px; min-width: 0; }
.relay-panel { grid-template-columns: minmax(0, 1fr); gap: 16px; overflow-wrap: anywhere; }
.card { align-content: start; padding: 18px; border: 1px solid var(--border); border-radius: var(--radius-lg); background: var(--surface); }
h3, p { margin: 0; }
h3 { font-size: 15px; }
p, .meta { color: var(--muted); font-size: 13px; line-height: 1.55; }
strong { color: var(--fg); }
.account { width: min(100%, 490px); margin: 0 auto; }
header, .row, .row label { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
header { justify-content: space-between; }
.activation { align-items: end; }
.activation label { display: grid; flex: 1 1 130px; }
.meta { column-gap: 24px; }
.roles { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 310px), 1fr)); gap: 16px; }
.roles .card { align-content: stretch; grid-template-rows: auto 1fr; }
.roles .btn { align-self: end; }
label, .row label { gap: 6px; font-size: 13px; }
input:not([type=checkbox]) { min-width: 0; width: 100%; flex: 1 1 130px; padding: 9px 10px; font: 13px var(--font-mono); background: var(--bg); color: var(--fg); border: 1px solid var(--border); border-radius: var(--radius); }
input[type=checkbox] { accent-color: var(--accent); }
input:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
.session form { justify-items: start; }
.digits { color: var(--accent); font: bold 28px var(--font-mono); letter-spacing: .14em; user-select: all; }
.stop, [role=alert] { color: var(--danger); }
.warning { color: var(--warning, var(--danger)); }
[role=status] { color: var(--success); }
</style>
