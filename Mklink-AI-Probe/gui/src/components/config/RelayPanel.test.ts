import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setLanguage } from '../../composables/useLanguage'
import RelayPanel from './RelayPanel.vue'
import { writeClipboard } from '../../lib/writeClipboard'
import RelayUsage from './RelayUsage.vue'
import { validServer, type RelayState, type Usage } from './relay'

vi.mock('../../lib/writeClipboard', () => ({ writeClipboard: vi.fn() }))
vi.mock('../../lib/runtimeEndpoint', () => ({ API_BASE: 'http://127.0.0.1:8765' }))

const base = 'http://127.0.0.1:8765/_runtime/relay/'
const identity = { server: 'https://test.example.com', email: 'user@example.com' }
const password = 'local-test-only'
const signedOut: RelayState = {
  server: '', email: '', role: '', phase: 'signed_out', code: '', peer: '', verification: '',
  streams: [], expires_at: 0, session_id: '', error: '',
}
const idle: RelayState = { ...signedOut, ...identity, phase: 'idle' }
const active: RelayState = {
  ...idle, role: 'engineer', phase: 'active', peer: 'peer@example.com',
  session_id: 'ab'.repeat(16), streams: ['control'], remaining_seconds: 300,
}
it('shows heartbeat and blocks opening a new dashboard until relay recovery', async () => {
  setLanguage('zh')
  const health = {
    path: 'system_proxy' as const, latency_ms: 83, heartbeat_age_s: 3, generation: 0,
    recovering: false, remaining_s: 0, events: [],
  }
  await open({ ...active, health })
  expect(field('health').text()).toContain('83 ms')
  expect(field('health').text()).toContain('3 秒前')
  expect(field('health').text()).toContain('经本机代理')
  current = { ...active, health: { ...health, recovering: true, remaining_s: 17 } }
  await vi.advanceTimersByTimeAsync(3000)
  await flushPromises()
  expect(field('health').text()).toContain('正在重连')
  expect(wrapper.find('[data-testid="relay-dashboard"]:enabled').exists()).toBe(false)
  expect(field('stop').exists()).toBe(true)
})

const usage: Usage = {
  today: { sent: 7, received: 1024, attributed: 1031 },
  month: { sent: 2048, received: 3072, attributed: 3072 },
  sessions: [
    { id: 'a', role: 'engineer', started_at: 1704067200, ended_at: null, sent: 7, received: 1024, attributed: 1031 },
    { id: 'b', role: 'site', started_at: 1704067200, ended_at: 1704067300, sent: 1024, received: 0, attributed: 0 },
  ],
}
const response = (data: unknown, ok = true) => ({ ok, json: async () => data })
const fetch = vi.fn()
let wrapper: VueWrapper
let current: RelayState
const field = (id: string) => wrapper.get('[data-testid="relay-' + id + '"]')
const input = (id: string) => (field(id).element as HTMLInputElement).value
async function open(state: RelayState, probeLabel = 'COM9') {
  current = state
  wrapper = mount(RelayPanel, { props: { probeLabel } })
  await flushPromises()
}
async function click(id: string) {
  await field(id).trigger('click')
  await flushPromises()
}
async function submit() {
  await wrapper.get('form').trigger('submit')
  await flushPromises()
}
async function tick(ms = 500) {
  await vi.advanceTimersByTimeAsync(ms)
  await flushPromises()
}
function posted(path: string) {
  const call = fetch.mock.calls.find(([url]) => url === base + path)
  expect(call?.[1]).toMatchObject({ method: 'POST', cache: 'no-store', redirect: 'error' })
  return JSON.parse(call![1].body)
}

beforeEach(() => {
  setLanguage('en')
  vi.useFakeTimers()
  vi.mocked(writeClipboard).mockReset()
  fetch.mockReset().mockImplementation(async (url: string) => response(url.endsWith('/usage') ? usage : current))
  vi.stubGlobal('fetch', fetch)
  vi.stubGlobal('WebSocket', class { close() {} })
})
afterEach(() => {
  wrapper?.unmount()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  setLanguage('zh')
})

it('accepts a relay origin or a local test server only', () => {
  for (const server of ['https://test.example.com', 'https://localhost:8081/', 'http://127.0.0.1:1234']) expect(validServer(server)).toBe(true)
  for (const server of ['http://test.example.com', 'http://127.0.0.1', 'https://u:p@test.example.com', 'https://host?token=1', 'https://host/a', 'https://host:99999', 'https://host#path']) {
    expect(validServer(server)).toBe(false)
  }
})

it('keeps only the approved viewer alive while background polling is suspended', async () => {
  const close = vi.fn()
  const sockets: string[] = []
  vi.stubGlobal('WebSocket', class {
    constructor(url: URL) { sockets.push(url.href) }
    close = close
  })
  await open({ ...active, transport: 'lan' })
  expect(sockets).toEqual(['ws://127.0.0.1:8765/_runtime/relay/presence/' + active.session_id])
  expect(wrapper.text()).toContain('No ID needed')
  await tick()
  expect(sockets).toHaveLength(1)
  current = { ...idle, error: 'disconnected', interruption: 'control_lost' }
  await tick()
  expect(close).toHaveBeenCalledOnce()
  expect(wrapper.text()).toContain('ending the LAN session')
})

it('uses the official origin by default and clears credentials before changing servers', async () => {
  await open(signedOut)
  await field('email').setValue(identity.email)
  await field('password').setValue(password)
  await click('custom-server')
  expect(input('password')).toBe('')
  await field('server').setValue(identity.server)
  await field('password').setValue(password)
  await click('custom-server')
  expect(input('password')).toBe('')
  await field('password').setValue(password)
  await submit()
  expect(posted('login')).toEqual({ email: identity.email, server: 'https://download.microkeenai.com', password })
})

it('shares with a single switch and requires explicit site confirmation before control', async () => {
  await open(idle)
  expect(field('share').attributes('aria-checked')).toBe('false')
  expect(wrapper.find('input[type=radio], input[type=checkbox]').exists()).toBe(false)
  expect(fetch.mock.calls.some(([, init]) => init.method === 'POST')).toBe(false)
  current = { ...active, role: 'site', phase: 'sharing', code: '01234567', remaining_seconds: 280, streams: ['control'] }
  await click('share')
  expect(posted('share')).toEqual({ streams: ['control'] })
  current = { ...current, phase: 'pending', remaining_seconds: 242 }
  await tick()
  expect(field('risk').text()).toContain('erase and flash')
  expect(field('approve').text()).toBe('Allow connection')
  expect(field('remaining').text()).toContain('242 s')
  await field('verification').setValue('012345')
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
  current = { ...current, phase: 'active', transport: 'lan', remaining_seconds: 3599 }
  await submit()
  expect(posted('approve')).toEqual({ verification: '012345' })
  expect(field('transport').text()).toBe('Direct LAN')
  expect(field('remaining').text()).toContain('3599 s')
  expect(wrapper.find('[data-testid="relay-dashboard"]').exists()).toBe(false)
  current = idle
  await click('stop')
  expect(field('share').attributes('aria-checked')).toBe('false')
})

it('never authorizes mixed scopes or carries a verification code across a scope change', async () => {
  await open({ ...active, role: 'site', phase: 'pending', remaining_seconds: 120 })
  await field('verification').setValue('012345')
  current = { ...current, streams: ['status', 'control'] }
  await tick()
  expect(input('verification')).toBe('')
  await field('verification').setValue('012345')
  await submit()
  expect(field('approve').attributes('disabled')).toBeDefined()
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
})

it('keeps LAN only under connection options and reports failure on both ends', async () => {
  await open(idle)
  expect(wrapper.find('[data-testid="relay-lan-only"]').exists()).toBe(false)
  await click('options')
  expect((field('lan-only').element as HTMLInputElement).checked).toBe(false)
  await field('lan-only').setValue(true)
  expect(wrapper.text()).toContain('internet access')
  current = { ...active, role: 'site', phase: 'sharing', code: '00001234', streams: ['control'], lan_only: true }
  await click('share')
  expect(posted('share')).toEqual({ streams: ['control'], lan_only: true })
  expect(field('lan-policy').text()).toContain('No relay')
  current = { ...idle, error: 'lan_unavailable' }
  await tick()
  expect(wrapper.text()).toContain('Direct LAN connection failed')
  expect(wrapper.find('[data-testid="relay-lan-only"]').exists()).toBe(false)
  await field('join-code').setValue('00012345')
  current = { ...active, phase: 'waiting', streams: ['control'], lan_only: true }
  await submit()
  expect(posted('join')).toEqual({ code: '00012345' })
  expect(field('lan-policy').text()).toContain('No relay')
  current = { ...idle, error: 'lan_unavailable' }
  setLanguage('zh')
  await tick()
  expect(wrapper.text()).toContain('局域网无法直连')
})

it('bounds server countdown without extending it on polls', async () => {
  await open({ ...active, phase: 'pending', role: 'site', remaining_seconds: 86400 })
  expect(field('remaining').text()).toContain('300 s')
  await tick(2000)
  expect(field('remaining').text()).toContain('298 s')
  current = { ...current, phase: 'active' }
  await tick()
  expect(field('remaining').text()).toContain('3600 s')
  current = { ...current, phase: 'pending', expires_at: 10, remaining_seconds: 77 }
  await tick()
  expect(field('remaining').text()).toContain('77 s')
  current = { ...current, remaining_seconds: 0, expires_at: Date.now() / 1000 + 5000 }
  await tick()
  await field('verification').setValue('123456')
  expect(field('approve').attributes('disabled')).toBeDefined()
})

it('reports unavailable control without retrying or changing permissions', async () => {
  await open(idle)
  fetch.mockResolvedValueOnce(response({ detail: 'unsupported_control' }, false))
  await click('share')
  await tick()
  expect(wrapper.text()).toContain('Unable to start debugging')
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/share'))).toHaveLength(1)
})

const controlSession: RelayState = {
  ...active, streams: ['control'], transport: 'relay', remaining_seconds: 3590, session_id: 'a',
}
const endpoint = { url: 'ws://127.0.0.1:39876', token: 'temporary-secret' }
const boundEndpoint = { ...endpoint, session_id: controlSession.session_id }
const remoteBase = 'http://127.0.0.1:8765/_runtime/remote-windows'

it('waits for a confirmed path and opens an independent control window without displaying credentials', async () => {
  await open({ ...controlSession, transport: 'negotiating' })
  expect(wrapper.find('[data-testid="relay-dashboard"]').exists()).toBe(false)
  current = controlSession
  await tick()
  expect(field('transport').text()).toBe('Cloud relay')
  expect(field('current-usage').text()).toContain('1.01 KiB')
  expect(wrapper.text()).toContain('remote_relay_connect')
  expect(field('dashboard').isVisible()).toBe(true)
  fetch.mockResolvedValueOnce(response(boundEndpoint)).mockResolvedValueOnce(response({ id: 'win' })).mockResolvedValueOnce(response({}))
  await click('dashboard')
  expect(posted('endpoint')).toEqual({ session_id: controlSession.session_id })
  const call = fetch.mock.calls.find(([url]) => url === remoteBase)!
  expect(JSON.parse(call[1].body)).toEqual(endpoint)
  expect(fetch.mock.calls.at(-1)?.[0]).toBe(remoteBase + '/win/open')
  expect(wrapper.html()).not.toContain(endpoint.token)
  expect(wrapper.html()).not.toContain(endpoint.url)
  expect(field('stop').exists()).toBe(true)
  await tick()
  expect(fetch.mock.calls.at(-1)?.[0]).toBe(base + 'state')
})

it('rejects a non-local temporary endpoint and hides untrusted connection errors', async () => {
  await open(controlSession)
  fetch.mockResolvedValueOnce(response({ ...boundEndpoint, session_id: 'other' }))
  await click('dashboard')
  expect(fetch.mock.calls.some(([url]) => url === remoteBase)).toBe(false)
  fetch.mockResolvedValueOnce(response({ ...boundEndpoint, url: 'ws://127.0.0.1:9000@another.example.com' }))
  await click('dashboard')
  expect(fetch.mock.calls.some(([url]) => url === remoteBase)).toBe(false)
  fetch.mockResolvedValueOnce(response(boundEndpoint)).mockResolvedValueOnce(response({ detail: endpoint.token }, false))
  await click('dashboard')
  expect(wrapper.text()).toContain('Could not open')
  expect(wrapper.html()).not.toContain(endpoint.token)
  expect(field('stop').exists()).toBe(true)
})

it('discards a late dashboard credential if the site stops sharing', async () => {
  await open(controlSession)
  let finish!: () => void
  fetch.mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve(response(boundEndpoint)) }))
  await click('dashboard')
  current = idle
  await tick()
  finish()
  await flushPromises()
  expect(fetch.mock.calls.some(([url]) => url === remoteBase)).toBe(false)
  expect(wrapper.html()).not.toContain(endpoint.token)
})

it('registers and signs in with one admin-issued code through the local runtime, then clears usage on logout', async () => {
  const store = vi.fn()
  vi.stubGlobal('localStorage', { setItem: store })
  vi.stubGlobal('sessionStorage', { setItem: store })
  await open(signedOut)
  expect(wrapper.find('[data-testid="relay-server"]').exists()).toBe(false)
  await click('register')
  await click('custom-server')
  await field('server').setValue(identity.server + '/')
  await field('email').setValue(identity.email)
  expect(wrapper.find('[data-testid="relay-code"]').exists()).toBe(false)
  expect(field('registration-help').text()).toContain('administrator')
  expect(field('registration-help').text()).toContain('10 minutes')
  await field('activation').setValue('0123 4567')
  await field('password').setValue(password)
  current = idle
  await submit()
  expect(posted('register')).toEqual({ ...identity, code: '01234567', password })
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
  expect(fetch.mock.calls.every(([url]) => url.startsWith(base))).toBe(true)
  expect(wrapper.html()).not.toContain(password)
  expect(store).not.toHaveBeenCalled()
  expect(field('usage').text()).toContain('Free of charge')
  current = signedOut
  await click('logout')
  expect(posted('logout')).toEqual({})
  expect(input('password')).toBe('')
  expect(wrapper.text()).not.toContain(identity.email)
  expect(wrapper.find('[data-testid="relay-usage"]').exists()).toBe(false)
})

it('rejects invalid registration details locally before submitting a one-time code', async () => {
  await open(signedOut)
  await click('register')
  await field('email').setValue(identity.email)
  for (const code of ['', '1234567', '123456789', '1234567a']) {
    await field('activation').setValue(code)
    await submit()
    expect(wrapper.get('[role="alert"]').text()).toContain('8 digits')
  }
  await field('activation').setValue('01234567')
  for (const value of ['short', ' '.repeat(12), 'a'.repeat(129)]) {
    await field('password').setValue(value)
    await submit()
    expect(wrapper.get('[role="alert"]').text()).toContain('12 to 128')
    expect(input('activation')).toBe('01234567')
  }
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('explains expired registration codes and lets existing users sign in without resending the code', async () => {
  await open(signedOut)
  await click('register')
  await field('email').setValue(identity.email)
  setLanguage('zh')
  for (const [detail, message] of [
    ['invalid_code', '联系管理员重新签发'], ['email_taken', '已有账号，去登录'],
    ['dns_unavailable', '系统 DNS'], ['proxy_unavailable', '本机代理也无法连接'],
  ]) {
    await field('activation').setValue('00012345')
    await field('password').setValue(password)
    fetch.mockResolvedValueOnce(response({ detail }, false))
    await submit()
    expect(wrapper.get('[role="alert"]').text()).toContain(message)
    expect(input('activation')).toBe('')
    expect(input('password')).toBe('')
    await tick(0)
  }
  await click('register')
  expect(input('email')).toBe(identity.email)
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  expect(wrapper.find('[data-testid="relay-activation"]').exists()).toBe(false)
  await field('password').setValue(password)
  current = idle
  await submit()
  expect(posted('login')).toEqual({ email: identity.email, server: 'https://download.microkeenai.com', password })
})

it('keeps normal shutdown a status message even when signing out ends the session', async () => {
  await open({ ...signedOut, error: 'stopped' })
  expect(wrapper.get('[role="status"]').text()).toContain('Session stopped')
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
})

it('validates sign-in, translates errors and never reflects raw endpoint details', async () => {
  await open(signedOut)
  await click('custom-server')
  await field('server').setValue('http://other.example.org')
  await field('email').setValue(identity.email)
  await submit()
  expect(wrapper.text()).toContain('HTTPS')
  await field('server').setValue(identity.server)
  await field('password').setValue('short')
  await submit()
  expect(wrapper.text()).toContain('12 to 128')
  expect(fetch).toHaveBeenCalledTimes(1)
  await field('password').setValue(password)
  fetch.mockResolvedValueOnce(response({ detail: 'invalid_credentials' }, false))
  await submit()
  expect(posted('login')).toEqual({ ...identity, password })
  expect(wrapper.text()).toContain('Incorrect email')
  expect(input('password')).toBe('')
  setLanguage('zh')
  await tick(0)
  expect(wrapper.text()).toContain('邮箱或密码错误')
  await field('password').setValue(password)
  fetch.mockResolvedValueOnce(response({ detail: 'account_disabled' }, false))
  await submit()
  expect(wrapper.text()).toContain('账号已停用，请联系管理员')
  await tick(0)
  await field('password').setValue(password)
  fetch.mockResolvedValueOnce(response({ detail: 'private details' }, false))
  await submit()
  expect(wrapper.text()).not.toContain('private details')
})

it('copies the original code, hides it after pairing, allows rejection and stops heartbeats on close', async () => {
  await open(idle)
  current = { ...active, role: 'site', phase: 'sharing', code: '00234567', remaining_seconds: 300 }
  await click('share')
  expect(posted('share')).toEqual({ streams: ['control'] })
  expect(field('stop').attributes('aria-checked')).toBe('true')
  expect(field('join-code').attributes('disabled')).toBeDefined()
  await click('copy')
  expect(writeClipboard).toHaveBeenCalledWith('00234567')
  expect(wrapper.text()).toContain('Copied')
  vi.mocked(writeClipboard).mockRejectedValueOnce(new Error('denied'))
  await click('copy')
  expect(wrapper.text()).toContain('Copy manually')
  expect(field('share-code').text()).toBe('00234567')
  current = { ...current, phase: 'pending', verification: '456789' }
  await tick()
  expect(wrapper.text()).not.toContain('456789')
  expect(wrapper.text()).not.toContain('00234567')
  expect(wrapper.text()).toContain('peer@example.com')
  expect(field('approve').attributes('disabled')).toBeDefined()
  current = idle
  await click('reject')
  expect(posted('reject')).toEqual({})
  wrapper.unmount()
  const count = fetch.mock.calls.length
  await tick(6000)
  expect(fetch).toHaveBeenCalledTimes(count)
})

it('never exposes expired or offline codes or joins while sharing', async () => {
  await open({ ...active, phase: 'sharing', role: 'site', code: '00001234', remaining_seconds: 2 })
  expect(field('share-code').text()).toBe('00001234')
  await submit()
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/join'))).toBe(false)
  fetch.mockRejectedValueOnce(new Error('offline'))
  await tick()
  expect(wrapper.find('[data-testid="relay-copy"]').exists()).toBe(false)
  await tick(3000)
  expect(wrapper.text()).not.toContain('00001234')
  expect(field('stop').attributes('disabled')).toBeUndefined()
})

it('permits engineering without a local probe and rejects malformed codes without truncating them', async () => {
  await open(idle, '')
  expect(field('share').attributes('disabled')).toBeDefined()
  expect(wrapper.get('a[href="#/config"]').exists()).toBe(true)
  for (const value of ['123456789', 'abcd12345678', '12', '1234-5678']) {
    await field('join-code').setValue(value)
    await submit()
    expect(field('join').attributes('disabled')).toBeDefined()
  }
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/join'))).toBe(false)
  await field('join-code').setValue(' 0012 3456 ')
  await submit()
  expect(posted('join')).toEqual({ code: '00123456' })
})

it('requires separate verification and allows stopping while approval is pending', async () => {
  await open({ ...active, role: 'site', phase: 'pending', remaining_seconds: 60 })
  await field('verification').setValue('1')
  await submit()
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
  await field('verification').setValue('001234')
  await submit()
  expect(posted('approve')).toEqual({ verification: '001234' })
  expect(wrapper.find('[data-testid="relay-approve"]').exists()).toBe(false)
  expect(field('stop').exists()).toBe(true)
  await tick()
  expect(wrapper.text()).toContain('Approved')
  current = { ...current, phase: 'active', transport: 'lan' }
  await tick()
  expect(wrapper.text()).toContain('Sharing this probe')
  current = idle
  await click('stop')
  expect(posted('stop')).toEqual({})
  expect(field('share').attributes('aria-checked')).toBe('false')
})

it('prevents approval after the invitation expires', async () => {
  await open({ ...active, role: 'site', phase: 'pending', remaining_seconds: 1 })
  await field('verification').setValue('123456')
  await tick(1100)
  expect(field('approve').attributes('disabled')).toBeDefined()
  await submit()
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/approve'))).toBe(false)
})

it('joins with leading zeroes, shows the separate engineer code, and ignores stale polls after stopping', async () => {
  await open(idle)
  await field('join-code').setValue('00123456')
  current = { ...active, phase: 'waiting', verification: '000123', expires_at: Date.now() / 1000 + 30 }
  await submit()
  expect(posted('join')).toEqual({ code: '00123456' })
  expect(field('pair-code').text()).toBe('000123')
  current = { ...active, transport: 'relay' }
  await tick()
  expect(input('session-id')).toBe(active.session_id)
  expect(field('dashboard').exists()).toBe(true)
  let release!: () => void
  const previous = current
  fetch.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve(response(previous)) }))
  await tick()
  current = idle
  await click('stop')
  release()
  await flushPromises()
  expect(wrapper.find('[data-testid="relay-dashboard"]').exists()).toBe(false)
  expect(field('join').text()).toBe('Connect')
})

it('shows Beijing dates and distinguishes sent, received and attributed bytes by day, month and role', async () => {
  await open(idle)
  expect(field('today').findAll('td').map(item => item.text())).toEqual(['7 B', '1.00 KiB', '1.01 KiB'])
  expect(field('month').findAll('td').map(item => item.text())).toEqual(['2.00 KiB', '3.00 KiB', '3.00 KiB'])
  expect(field('today').findAll('td')[2]!.attributes('title')).toBe('1031 B')
  expect(wrapper.get('details').text()).toContain('2024-01-01 08:00:00')
  expect(wrapper.get('details').text()).toContain('Ongoing')
  expect(field('usage').attributes('open')).toBeUndefined()
  const site = wrapper.get('details details').findAll('tbody tr')[1]!
  expect(site.text()).toContain('Site')
  expect(site.findAll('td').slice(2).map(item => item.text())).toEqual(['1.00 KiB', '0 B', '0 B'])
  await click('refresh')
  expect(fetch.mock.calls.filter(([url]) => url === base + 'usage')).toHaveLength(2)
})

it('refreshes usage serially only while active and discards stale results after ending the session', async () => {
  wrapper = mount(RelayUsage, { props: { active: true } })
  await flushPromises()
  await tick(20000)
  await click('refresh')
  await tick(29999)
  expect(fetch).toHaveBeenCalledTimes(2)
  let release!: () => void
  fetch.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve(response(usage)) }))
  await tick(1)
  expect(fetch).toHaveBeenCalledTimes(3)
  fetch.mockResolvedValueOnce(response({ ...usage, today: { ...usage.today, sent: 99 } }))
  await wrapper.setProps({ active: false })
  await flushPromises()
  release()
  await tick(60000)
  expect(field('today').text()).toContain('99 B')
  expect(fetch).toHaveBeenCalledTimes(4)
})
