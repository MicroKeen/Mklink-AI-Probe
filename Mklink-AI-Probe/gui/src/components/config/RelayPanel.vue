<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { tr } from '../../composables/useLanguage'
import { accessMode, OFFICIAL_RELAY, relayError, relayRequest, transportLabel, validServer, type Action, type RelayState } from './relay'
import RelayDashboard from './RelayDashboard.vue'
import RelayPreview from './RelayPreview.vue'
import RelayUsage from './RelayUsage.vue'

defineProps<{ probeLabel?: string }>()
const emit = defineEmits<{ 'session-change': [inProgress: boolean] }>()

const state = ref<RelayState>()
const signingUp = ref(false)
const server = ref(OFFICIAL_RELAY)
const customServer = ref(false)
const email = ref('')
const password = ref('')
const activation = ref('')
const codeSent = ref(false)
const control = ref(false)
const lanOnly = ref(false)
const rtt = ref(false)
const superwatch = ref(false)
const joinCode = ref('')
const verification = ref('')
const approving = ref(false)
const action = ref<Action>()
const error = ref('')
const offline = ref(false)
const now = ref(performance.now())
const deadline = ref(0)
const signedIn = computed(() => !!state.value && state.value.phase !== 'signed_out')
const remaining = computed(() => Math.max(0, Math.ceil((deadline.value - now.value) / 1000)))
const mode = computed(() => accessMode(state.value?.streams || []))
const isControl = computed(() => mode.value === 'control')
const reporting = computed(() => state.value?.phase === 'active')
const transport = computed(() => transportLabel(state.value?.transport || (reporting.value && mode.value === 'preview' ? 'relay' : '')))
const readyForControl = computed(() => {
  const session = state.value
  return isControl.value && remaining.value > 0 && !!session?.session_id && !busy.value
    && (session.transport === 'lan' || session.transport === 'relay' && !session.lan_only)
})
const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value))
const busy = computed(() => !!action.value)
const canApprove = computed(() => {
  const session = state.value
  return !approving.value && !busy.value && !offline.value && remaining.value > 0
    && session?.phase === 'pending' && session.role === 'site' && !!session.peer && !!session.session_id
    && mode.value !== 'unknown' && /^\d{6}$/.test(verification.value)
})
const message = computed(() => error.value || state.value?.error)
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
    password.value = activation.value = joinCode.value = verification.value = ''
    control.value = lanOnly.value = rtt.value = superwatch.value = codeSent.value = false
    approving.value = false
    if (next.phase !== 'signed_out') signingUp.value = false
    if (next.phase === 'signed_out') email.value = ''
    if (next.phase === 'pending') error.value = ''
  }
  const active = next.phase === 'active'
  const limit = active ? 3600 : 300
  const seconds = next.remaining_seconds ?? (next.expires_at - Date.now() / 1000)
  now.value = performance.now()
  const candidate = now.value + (Number.isFinite(seconds) ? Math.max(0, Math.min(limit, seconds)) : 0) * 1000
  // An old server may report an absolute expiry far ahead of local time.
  // Polls must not keep resetting that countdown to the full invitation TTL.
  deadline.value = prior?.session_id === next.session_id && (prior?.phase === 'active') === active
    && !!next.session_id ? Math.min(deadline.value, candidate) : candidate
  state.value = next
  offline.value = false
  if (prior?.phase !== next.phase) emit('session-change', !['idle', 'signed_out'].includes(next.phase))
}

function resetCredentials() {
  password.value = activation.value = error.value = ''
  codeSent.value = false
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
  const streams = control.value ? ['control'] : ['status']
  if (!control.value && rtt.value) streams.push('rtt')
  if (!control.value && superwatch.value) streams.push('superwatch')
  void transact('share', control.value && lanOnly.value ? { streams, lan_only: true } : { streams })
}

function join() {
  if (!offline.value && /^\d{8}$/.test(joinCode.value)) void transact('join', { code: joinCode.value })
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
    <p v-else-if="message" :role="['ended', 'stopped'].includes(message) ? 'status' : 'alert'">{{ relayError(message) }}</p>
    <p v-if="!state && !offline">{{ tr('正在读取本机状态…', 'Reading local status…') }}</p>
    <section v-else-if="state?.phase === 'signed_out'" class="card account">
      <header>
        <h3>{{ signingUp ? tr('注册协助账号', 'Create an account') : tr('登录远程协助', 'Sign in to remote assistance') }}</h3>
        <button type="button" class="btn" :disabled="busy" data-testid="relay-register" @click="toggleRegistration">
          {{ signingUp ? tr('已有账号，去登录', 'Back to sign-in') : tr('注册账号', 'Create account') }}
        </button>
      </header>
      <form autocomplete="off" @submit.prevent="authenticate()">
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
        <div class="row server">
          <span>{{ customServer ? tr('自定义服务', 'Custom service') : tr('MKLink 官方服务', 'Official MKLink service') }}</span>
          <button class="link" type="button" data-testid="relay-custom-server" :disabled="busy" :aria-pressed="customServer" @click="switchServer">
            {{ customServer ? tr('恢复官方服务', 'Use official service') : tr('自定义地址', 'Custom address') }}
          </button>
        </div>
        <label v-if="customServer">{{ tr('服务地址', 'Service address') }}
          <input v-model.trim="server" type="url" data-testid="relay-server" placeholder="https://relay.example.com" required :disabled="busy" @input="resetCredentials" />
        </label>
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
        <div><strong>{{ state.email }}</strong><p>{{ state.server === OFFICIAL_RELAY ? tr('MKLink 官方服务', 'Official MKLink service') : state.server }}</p></div>
        <button class="btn" data-testid="relay-logout" :disabled="busy" @click="transact('logout')">
          {{ state.phase === 'idle' ? tr('退出登录', 'Sign out') : tr('停止并退出登录', 'Stop and sign out') }}
        </button>
      </header>
      <div v-if="state.phase === 'idle'" class="roles">
        <section class="card">
          <h3>{{ tr('现场 · 共享本机下载器', 'Site · Share this probe') }}</h3>
          <p>{{ tr('当前下载器', 'Current probe') }} · <strong>{{ probeLabel || tr('请先在配置页连接下载器', 'Connect a probe in Config first') }}</strong></p>
          <fieldset class="scope">
            <legend>{{ tr('选择授权范围', 'Choose access') }}</legend>
            <label :class="{ selected: !control }">
              <input v-model="control" data-testid="relay-readonly" type="radio" :value="false" :disabled="busy" />
              {{ tr('只读查看', 'Read only') }}
            </label>
            <label :class="{ selected: control }">
              <input v-model="control" data-testid="relay-control" type="radio" :value="true" :disabled="busy" />
              {{ tr('调试与烧录', 'Debug and flash') }}
            </label>
          </fieldset>
          <template v-if="control">
            <p class="risk">{{ tr('批准后，工程师可暂停、复位、写入内存、擦除和烧录芯片。烧录时现场会收到固件。请确认目标设备允许操作。', 'Approval allows the engineer to halt, reset, write memory, erase and flash the chip. Flashing sends firmware to the site. Confirm the target is safe to operate.') }}</p>
            <label class="row"><input v-model="lanOnly" type="checkbox" data-testid="relay-lan-only" :disabled="busy" />{{ tr('仅局域网', 'LAN only') }}</label>
            <p v-if="lanOnly">{{ tr('登录和配对仍需联网。无法直连时结束协助，设备数据不经中继。', 'Sign-in and pairing still need internet access. If direct LAN fails, the session ends. Probe data never uses the relay.') }}</p>
          </template>
          <template v-else>
            <div class="row">
              <label><input type="checkbox" checked disabled />{{ tr('探针状态', 'Probe status') }}</label>
              <label><input v-model="rtt" type="checkbox" data-testid="relay-rtt" :disabled="busy" />RTT</label>
              <label><input v-model="superwatch" type="checkbox" data-testid="relay-superwatch" :disabled="busy" />SuperWatch</label>
            </div>
            <p>{{ tr('仅读取所选数据。请先在仪表盘开启所需采集。', 'Only the selected data is shared. Start any required capture in the dashboard first.') }}</p>
            <p v-if="rtt" class="warning">{{ tr('RTT 将分享现场原始日志，可能包含敏感信息。', 'RTT shares raw logs from the site, which may contain sensitive information.') }}</p>
          </template>
          <button class="btn btn-primary" data-testid="relay-share" :disabled="busy || offline" @click="share">{{ tr('生成连接码', 'Generate connection code') }}</button>
        </section>
        <form class="card" @submit.prevent="join">
          <h3>{{ tr('工程师 · 连接远端下载器', 'Engineer · Connect to a remote probe') }}</h3>
          <p>{{ tr('向现场索取连接码。双方核对身份后，按现场批准的范围查看数据或操作下载器。', 'Ask the site for a connection code. Once both sides verify the session, the site decides what you can view or control.') }}</p>
          <label>{{ tr('现场连接码', 'Site connection code') }}
            <input v-model.trim="joinCode" data-testid="relay-join-code" autocomplete="off" inputmode="numeric" maxlength="8" pattern="[0-9]{8}" :placeholder="tr('8 位数字', '8 digits')" required :disabled="busy" />
          </label>
          <p>{{ tr('无需配置端口。工程与 AI 环境保留在本机。', 'No port setup is needed. Your project and AI tools stay on this computer.') }}</p>
          <button class="btn btn-primary" data-testid="relay-join" :disabled="busy || offline || !/^\d{8}$/.test(joinCode)">{{ tr('申请加入', 'Request access') }}</button>
        </form>
      </div>

      <section v-else class="card session" :data-phase="state.phase">
        <header>
          <h3 v-if="state.phase === 'sharing'">{{ tr('等待工程师加入', 'Waiting for an engineer') }}</h3>
          <h3 v-else-if="state.phase === 'waiting'">{{ tr('等待现场批准', 'Waiting for site approval') }}</h3>
          <h3 v-else-if="state.phase === 'pending'">{{ approving ? tr('已批准，正在连接…', 'Approved. Connecting…') : tr('请核对工程师身份', 'Verify the engineer') }}</h3>
          <h3 v-else-if="isControl">{{ state.role === 'site' ? tr('正在共享本机下载器', 'Sharing this probe') : tr('远程调试与烧录', 'Remote debugging and flashing') }}</h3>
          <h3 v-else>{{ state.role === 'site' ? tr('正在只读分享', 'Sharing read-only data') : tr('远程只读监测', 'Remote read-only monitoring') }}</h3>
          <button v-if="state.phase !== 'pending' || approving" class="btn stop" data-testid="relay-stop" :disabled="busy" @click="transact('stop')">{{ tr('停止协助', 'Stop session') }}</button>
          <button v-else class="btn stop" data-testid="relay-reject" :disabled="busy" @click="transact('reject')">{{ tr('拒绝连接', 'Decline') }}</button>
        </header>
        <div class="row meta">
          <strong v-if="transport" class="path" data-testid="relay-transport">{{ transport }}</strong>
          <span v-if="isControl && state.lan_only" data-testid="relay-lan-policy">{{ tr('仅局域网 · 不使用中继', 'LAN only · No relay') }}</span>
          <span v-if="state.peer">{{ tr('对方账号', 'Peer') }} <strong>{{ state.peer }}</strong></span>
          <span v-if="state.role === 'site' && probeLabel">{{ tr('下载器', 'Probe') }} <strong>{{ probeLabel }}</strong></span>
          <span v-if="isControl">{{ tr('授权范围', 'Access') }} <strong class="stop">{{ tr('调试与烧录', 'Debug and flash') }}</strong></span>
          <span v-else-if="mode === 'preview'">{{ tr('只读范围', 'Read only') }} <strong>{{ tr('探针状态', 'Probe status') }}{{ state.streams.includes('rtt') ? ' · RTT' : '' }}{{ state.streams.includes('superwatch') ? ' · SuperWatch' : '' }}</strong></span>
          <span v-if="state.remaining_seconds != null || state.expires_at" data-testid="relay-remaining">{{ tr('剩余时间', 'Time left') }} {{ remaining }} s</span>
        </div>
        <p v-if="mode === 'unknown'" role="alert">{{ tr('无法确认授权范围，请停止并重新配对。', 'Access scope is unknown. Stop and pair again.') }}</p>
        <p v-if="isControl && state.role === 'site'" class="risk" data-testid="relay-risk">
          {{ tr('此权限允许工程师暂停或复位目标、读写内存、擦除和烧录芯片。请核对下载器与工程师身份。停止共享不会撤销已经执行的写入。', 'The engineer can halt or reset the target, read and write memory, erase and flash the chip. Verify the probe and engineer. Stopping cannot undo writes already made.') }}
        </p>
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
          <button class="btn btn-primary" :class="{ authorize: isControl }" data-testid="relay-approve" :disabled="!canApprove">
            {{ isControl ? tr('核对并授权远程调试与烧录', 'Verify and authorize debugging and flashing') : tr('核对并批准只读分享', 'Verify and grant read-only access') }}
          </button>
        </form>
        <template v-else-if="reporting && state.role === 'engineer' && !offline && (readyForControl || mode === 'preview')">
          <RelayDashboard v-if="isControl" :key="state.session_id" :session-id="state.session_id" />
          <label v-if="state.session_id">{{ tr('会话 ID · 可供本机 MCP 工具读取', 'Session ID for local MCP tools') }}
            <input data-testid="relay-session-id" readonly :value="state.session_id" @focus="($event.target as HTMLInputElement).select()" @click="($event.target as HTMLInputElement).select()" />
          </label>
          <p>{{ tr('使用本机 AI 时，仅将会话 ID 交给', 'For local AI, pass only this session ID to') }} <code>{{ isControl ? 'remote_relay_connect' : 'remote_relay_snapshot' }}</code>{{ tr('，请勿提供密码或配对码。', '. Keep passwords and pairing codes private.') }}</p>
          <RelayPreview v-if="!isControl" :key="state.session_id" :sample="state.sample" :streams="state.streams" />
        </template>
        <p v-else-if="reporting && state.streams.includes('rtt')" class="warning">{{ tr('正在分享可能包含敏感信息的 RTT 日志原文。', 'Sharing raw RTT logs that may contain sensitive information.') }}</p>
        <p>{{ tr('请保持此面板打开。离开后若连续 60 秒无人查看，会话将自动停止。', 'Keep this panel open. Sessions end automatically after 60 seconds without a viewer.') }}</p>
      </section>

      <RelayUsage :key="state.email + '@' + state.server" :active="reporting" :session-id="state.session_id" :transport="state.transport" />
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
.roles .card { display: flex; flex-direction: column; margin-top: 0; }
.roles .btn { margin-top: auto; }
.server { justify-content: space-between; color: var(--muted); font-size: 13px; }
.link { background: none; border: 0; padding: 4px; color: var(--accent); font: inherit; cursor: pointer; }
.link:hover { text-decoration: underline; }
.scope { display: flex; flex-wrap: wrap; gap: 8px; margin: 0; min-width: 0; padding: 0; border: 0; }
.scope legend { padding: 0 0 6px; font-size: 13px; }
.scope label { display: flex; align-items: center; padding: 9px 12px; flex: 1 1 auto; border: 1px solid var(--border); border-radius: var(--radius); cursor: pointer; }
.scope label.selected, .path { color: var(--accent); border-color: currentColor; background: color-mix(in srgb, var(--accent) 7%, transparent); }
.path { border-radius: var(--radius); padding: 4px 10px; }
.risk { padding: 10px 12px; border-left: 3px solid var(--danger); background: color-mix(in srgb, var(--danger) 6%, transparent); color: var(--fg); }
.btn.authorize { background: var(--danger); border-color: var(--danger); color: var(--on-solid); }
label, .row label { gap: 6px; font-size: 13px; }
input:not([type=checkbox], [type=radio]) { min-width: 0; width: 100%; padding: 9px 10px; font: 13px var(--font-mono); background: var(--bg); color: var(--fg); border: 1px solid var(--border); border-radius: var(--radius); }
input[type=checkbox], input[type=radio] { accent-color: var(--accent); }
input:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
.session form { justify-items: start; }
.digits { color: var(--accent); font: bold 28px var(--font-mono); letter-spacing: .14em; user-select: all; }
.stop, [role=alert] { color: var(--danger); }
.warning { color: var(--warn); }
[role=status] { color: var(--success); }
</style>
