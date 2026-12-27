<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowRight, Check, Copy, Settings2, Usb } from '@lucide/vue'
import { tr } from '../../composables/useLanguage'
import { writeClipboard } from '../../lib/writeClipboard'
import type { RelayState } from './relay'

const props = defineProps<{
  state: RelayState
  probeLabel?: string
  remaining: number
  offline: boolean
  busy: boolean
}>()
const emit = defineEmits<{ share: [lanOnly: boolean]; stop: []; join: [code: string] }>()
const options = ref(false)
const lanOnly = ref(false)
const input = ref('')
const sharing = computed(() => props.state.phase === 'sharing')
const code = computed(() => {
  const { code, role, streams } = props.state
  return sharing.value && role === 'site' && streams?.length === 1 && streams[0] === 'control'
    && !props.offline && props.remaining > 0 && /^\d{8}$/.test(code) ? code : ''
})
const canShare = computed(() => !props.busy && !props.offline && !!props.probeLabel && !sharing.value)
const joinCode = computed(() => input.value.replace(/\s+/g, ''))
const malformed = computed(() => !/^\d{0,8}$/.test(joinCode.value))
const canJoin = computed(() => !props.busy && !props.offline && !sharing.value && /^\d{8}$/.test(joinCode.value))
const copied = ref<'ok' | 'error'>()
let timer: number | undefined
watch(sharing, () => {
  options.value = lanOnly.value = false
  input.value = ''
})
watch(code, () => { copied.value = undefined })
onBeforeUnmount(() => window.clearTimeout(timer))

function toggle() {
  if (sharing.value) emit('stop')
  else if (canShare.value) emit('share', lanOnly.value)
}

async function copyCode() {
  const value = code.value
  if (!value) return
  try {
    await writeClipboard(value)
    if (value !== code.value) return
    copied.value = 'ok'
  } catch {
    if (value !== code.value) return
    copied.value = 'error'
  }
  window.clearTimeout(timer)
  timer = window.setTimeout(() => { copied.value = undefined }, 2400)
}
</script>

<template>
  <div class="pairing" :data-phase="state.phase">
    <section>
      <div class="heading">
        <h3>{{ tr('共享本机下载器', 'Share this probe') }}</h3>
        <button class="switch" type="button" role="switch" :aria-checked="sharing"
          :aria-label="sharing ? tr('停止协助', 'Stop session') : tr('开启共享，生成连接码', 'Share this probe and get a code')"
          :data-testid="sharing ? 'relay-stop' : 'relay-share'" :disabled="busy || (!sharing && !canShare)" @click="toggle" />
        <button v-if="!sharing" type="button" class="options" data-testid="relay-options" :aria-expanded="options" @click="options = !options">
          <Settings2 :size="15" aria-hidden="true" />{{ lanOnly ? tr('仅局域网', 'LAN only') : tr('连接选项', 'Connection options') }}
        </button>
        <span v-else-if="state.lan_only" class="policy" data-testid="relay-lan-policy">{{ tr('仅局域网 · 不使用中继', 'LAN only · No relay') }}</span>
      </div>
      <div v-if="options && !sharing" class="settings">
        <label><input v-model="lanOnly" type="checkbox" data-testid="relay-lan-only" :disabled="busy" />{{ tr('仅局域网', 'LAN only') }}</label>
        <p>{{ tr('登录和配对仍需联网。开启后，无法直连时将结束协助。', 'Sign-in and pairing still need internet access. With LAN only, the session ends if a direct connection fails.') }}</p>
      </div>
      <div v-if="probeLabel" class="probe"><Usb :size="16" aria-hidden="true" />{{ probeLabel }}</div>
      <template v-if="sharing">
        <template v-if="code">
          <div class="code-info">
            <span>{{ tr('本机连接码', 'Your connection code') }}</span>
            <span data-testid="relay-remaining">{{ tr('剩余', 'Expires in') }} {{ Math.floor(remaining / 60) }}:{{ String(remaining % 60).padStart(2, '0') }}</span>
          </div>
          <div class="code-line">
            <output data-testid="relay-share-code"><span>{{ code.slice(0, 4) }}</span><span>{{ code.slice(4) }}</span></output>
            <button type="button" data-testid="relay-copy" :aria-label="tr('复制连接码', 'Copy code')" :title="tr('复制连接码', 'Copy code')" @click="copyCode">
              <Check v-if="copied === 'ok'" :size="20" aria-hidden="true" /><Copy v-else :size="20" aria-hidden="true" />
            </button>
            <span v-if="copied" role="status">{{ copied === 'ok' ? tr('已复制', 'Copied') : tr('请手动复制', 'Copy manually') }}</span>
          </div>
          <p>{{ tr('把连接码发给可信的工程师，等待对方连接。', 'Send this code to the engineer you trust and wait for them to connect.') }}</p>
        </template>
        <p v-else>{{ offline ? tr('正在恢复连接…', 'Reconnecting…') : tr('连接码已失效，请关闭后重新开启共享。', 'Code unavailable. Turn sharing off and back on to get a new code.') }}</p>
      </template>
      <p v-else-if="!probeLabel" class="missing">
        {{ tr('本机未连接下载器', 'No local probe connected') }}
        <a href="#/config">{{ tr('去连接下载器', 'Connect a probe') }} <ArrowRight :size="14" aria-hidden="true" /></a>
      </p>
      <p v-else>{{ tr('开启共享即可生成连接码。你确认连接后，对方可调试和烧录。', 'Turn on sharing to get a code. Once you confirm the connection, the engineer can debug and flash the target.') }}</p>
    </section>

    <section>
      <h3>{{ tr('连接对方下载器', 'Connect to another probe') }}</h3>
      <form @submit.prevent="canJoin && emit('join', joinCode)">
        <input v-model="input" data-testid="relay-join-code" autocomplete="off" inputmode="numeric" required :aria-invalid="malformed"
          :aria-label="tr('对方的连接码', 'Connection code')" :placeholder="tr('输入对方的 8 位连接码', 'Enter their 8-digit code')" :disabled="sharing || busy" />
        <button class="btn btn-primary" data-testid="relay-join" :disabled="!canJoin">
          {{ tr('连接', 'Connect') }}<ArrowRight :size="17" aria-hidden="true" />
        </button>
      </form>
      <p v-if="malformed" role="alert">{{ tr('连接码应为 8 位数字，可以包含空格。', 'Enter 8 digits. Spaces are allowed.') }}</p>
      <p v-else>{{ sharing ? tr('如需连接对方，请先关闭本机共享。', 'Turn off sharing before connecting to another probe.')
        : tr('优先局域网直连，无法直连时自动使用云端中继。', 'Connects directly over LAN when possible, otherwise via the cloud relay.') }}</p>
    </section>
  </div>
</template>

<style scoped>
.pairing { display: grid; grid-template-columns: minmax(0, 1fr); }
section { padding: clamp(23px, 4vh, 40px) 0; }
section + section { border-top: 1px solid var(--border); }
.heading, .probe, .code-line, .code-info, .settings, .settings label, .missing, button, a { display: flex; align-items: center; gap: 8px; }
.heading, .settings, .missing, .code-line { flex-wrap: wrap; gap: 12px; }
h3 { font-size: clamp(19px, 2vw, 24px); font-weight: 600; line-height: 1.4; color: var(--fg); margin: 0; }
p, .probe, .code-info, .policy { margin: 12px 0 0; line-height: 1.55; color: var(--muted); font-size: 14px; }
.probe { color: var(--fg); margin-top: 19px; }
.probe svg { color: var(--muted); }
.probe + p { margin-top: 7px; }
button:not(.btn) { border: 0; padding: 0; cursor: pointer; color: var(--muted); font: inherit; }
.options, .code-line button { background: none; }
[role=alert] { color: var(--danger); }
button:disabled { cursor: not-allowed; opacity: .55; }
button:focus-visible, input:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.heading .switch { width: 46px; height: 26px; border-radius: 16px; padding: 3px; background: color-mix(in srgb, var(--muted) 60%, transparent); }
.switch::after { content: ''; width: 20px; height: 20px; border-radius: 50%; background: white; box-shadow: 0 1px 3px #0003; }
.switch[aria-checked=true] { background: var(--accent); }
.switch[aria-checked=true]::after { transform: translateX(20px); }
@media (prefers-reduced-motion: no-preference) { .switch::after { transition: transform .16s; } }
.options, .policy { margin: 0 0 0 auto; font-size: 13px; }
.heading .options { padding: 6px 0; font-size: 13px; }
.options:hover, .options[aria-expanded=true], .code-line button:hover, a { color: var(--accent); }
a { text-decoration: none; gap: 3px; }
a:hover { text-decoration: underline; }
.settings { padding: 12px 14px; margin-top: 14px; background: var(--surface); border-radius: var(--radius); font-size: 14px; }
.settings p { font-size: 13px; margin: 0; }
.settings input { accent-color: var(--accent); }
.code-info { margin-top: 18px; gap: 16px; font-variant-numeric: tabular-nums; }
.code-line { margin: 2px 0; }
output { display: flex; gap: .38em; font: 500 clamp(30px, 4vw, 46px)/1.3 var(--font-mono); letter-spacing: .04em; user-select: all; }
.code-line button { padding: 7px; }
[role=status] { font-size: 13px; color: var(--muted); }
form { display: grid; grid-template-columns: minmax(0, 1fr) minmax(130px, 26%); gap: 14px; margin-top: 22px; }
form input { min-width: 0; background: var(--bg); color: var(--fg); border: 1px solid var(--border); border-radius: 8px; padding: 0 16px; font: 500 21px var(--font-mono); letter-spacing: .08em; }
form input::placeholder { font: 400 15px var(--font-body); letter-spacing: normal; color: var(--muted); }
form .btn { justify-content: center; font-size: 16px; font-weight: 600; border-radius: 8px; }
form .btn:disabled { opacity: 1; color: var(--muted); border-color: transparent; background: color-mix(in srgb, var(--accent) 16%, var(--surface)); }
form input, form .btn { height: 52px; }
@media (max-width: 600px) {
  form { gap: 10px; grid-template-columns: minmax(0, 1fr) 100px; }
  form input { padding: 0 10px; }
  form input::placeholder { font-size: 13px; }
}
@media (max-width: 420px) { form { grid-template-columns: minmax(0, 1fr); } }
</style>
