import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setLanguage } from '../../composables/useLanguage'
import RelayPanel from './RelayPanel.vue'
import RelayPreview from './RelayPreview.vue'
import RelayUsage from './RelayUsage.vue'
import { validServer, type RelaySample, type RelayState, type Usage } from './relay'

vi.mock('../../lib/runtimeEndpoint', () => ({ API_BASE: 'http://127.0.0.1:8765' }))

const base = 'http://127.0.0.1:8765/_runtime/relay/'
const identity = { server: 'https://test.example.com', email: 'user@example.com' }
const password = 'local-test-only'
const signedOut: RelayState = {
  server: '', email: '', role: '', phase: 'signed_out', code: '', peer: '', verification: '',
  streams: [], expires_at: 0, session_id: '', sample: null, error: '',
}
const idle: RelayState = { ...signedOut, ...identity, phase: 'idle' }
const active: RelayState = {
  ...idle, role: 'engineer', phase: 'active', peer: 'peer@example.com',
  session_id: 'ab'.repeat(16), streams: ['status', 'rtt', 'superwatch'],
}
const preview: RelaySample = {
  ts: 1700000000000, status: { connected: true, model: 'MKLink', mcu: 'STM32' },
  rtt: { text: 'log <b>untrusted</b>', dropped: 128 }, superwatch: { values: [1, null], dropped: 0 },
}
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
async function open(state: RelayState) {
  current = state
  wrapper = mount(RelayPanel)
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
  fetch.mockReset().mockImplementation(async (url: string) => response(url.endsWith('/usage') ? usage : current))
  vi.stubGlobal('fetch', fetch)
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

it('requests control only after an explicit choice and makes approval a separate site action', async () => {
  await open(idle)
  expect((field('readonly').element as HTMLInputElement).checked).toBe(true)
  await field('rtt').setValue(true)
  await field('control').setValue(true)
  expect(wrapper.find('[data-testid="relay-rtt"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('erase and flash')
  current = { ...active, role: 'site', phase: 'sharing', code: '01234567', remaining_seconds: 280, streams: ['control'] }
  await click('share')
  expect(posted('share')).toEqual({ streams: ['control'] })
  current = { ...current, phase: 'pending', remaining_seconds: 242 }
  await tick()
  expect(field('risk').text()).toContain('erase and flash')
  expect(field('approve').text()).toContain('debugging and flashing')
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
  expect((field('readonly').element as HTMLInputElement).checked).toBe(true)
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

it('allows LAN only for explicit control invitations and reports failure on both ends', async () => {
  await open(idle)
  expect(wrapper.find('[data-testid="relay-lan-only"]').exists()).toBe(false)
  await field('control').setValue(true)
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

it('uses server countdown despite clock skew and bounds the legacy fallback without extending it on polls', async () => {
  await open({ ...active, phase: 'pending', role: 'site', expires_at: Date.now() / 1000 + 86400 })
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

it('offers a new read-only invitation on unsupported control without silently resubmitting', async () => {
  await open(idle)
  await field('control').setValue(true)
  fetch.mockResolvedValueOnce(response({ detail: 'unsupported_control' }, false))
  await click('share')
  await tick()
  expect(wrapper.text()).toContain('new read-only session')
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
  expect(wrapper.find('[data-testid="relay-preview"]').exists()).toBe(false)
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

it('activates an account through the local runtime, then clears credentials and usage on logout', async () => {
  const store = vi.fn()
  vi.stubGlobal('localStorage', { setItem: store })
  vi.stubGlobal('sessionStorage', { setItem: store })
  await open(signedOut)
  expect(wrapper.find('[data-testid="relay-server"]').exists()).toBe(false)
  await click('register')
  await click('custom-server')
  await field('server').setValue(identity.server + '/')
  await field('email').setValue(identity.email)
  await click('code')
  expect(posted('code')).toEqual(identity)
  expect(wrapper.text()).toContain('10 minutes')
  await field('activation').setValue('01234567')
  await field('password').setValue(password)
  current = idle
  await submit()
  expect(posted('register')).toEqual({ ...identity, code: '01234567', password })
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
  await click('register')
  fetch.mockResolvedValueOnce(response({ detail: 'mail_unavailable' }, false))
  await click('code')
  expect(wrapper.text()).toContain('管理员')
  await tick(0)
  fetch.mockResolvedValueOnce(response({ detail: 'private details' }, false))
  await click('code')
  expect(wrapper.text()).not.toContain('private details')
})

it('shares only status by default, allows rejecting a peer and stops heartbeats when closed', async () => {
  await open(idle)
  current = { ...active, role: 'site', phase: 'sharing', code: '00234567', expires_at: Date.now() / 1000 + 300, streams: ['status'] }
  await click('share')
  expect(posted('share')).toEqual({ streams: ['status'] })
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

it('requires explicit stream selection and separate verification before site approval', async () => {
  await open(idle)
  await field('rtt').setValue(true)
  await field('superwatch').setValue(true)
  expect(wrapper.text()).toContain('sensitive information')
  current = { ...active, role: 'site', phase: 'pending', expires_at: Date.now() / 1000 + 60 }
  await click('share')
  expect(posted('share')).toEqual({ streams: ['status', 'rtt', 'superwatch'] })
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
  current = { ...current, phase: 'active', sample: preview }
  await tick()
  expect(wrapper.text()).toContain('Sharing read-only data')
  expect(wrapper.text()).not.toContain('untrusted')
  current = idle
  await click('stop')
  expect(posted('stop')).toEqual({})
  expect((field('rtt').element as HTMLInputElement).checked).toBe(false)
})

it('prevents approval after the invitation expires', async () => {
  await open({ ...active, role: 'site', phase: 'pending', expires_at: Date.now() / 1000 + 1 })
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
  current = { ...active, sample: preview }
  await tick()
  expect(input('session-id')).toBe(active.session_id)
  expect(field('preview').text()).toContain('STM32')
  expect(field('rtt-tail').text()).toBe(preview.rtt!.text)
  expect(field('rtt-tail').find('b').exists()).toBe(false)
  expect(wrapper.text()).toContain('128 B')
  let release!: () => void
  const previous = current
  fetch.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve(response(previous)) }))
  await tick()
  current = idle
  await click('stop')
  release()
  await flushPromises()
  expect(wrapper.find('[data-testid="relay-preview"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('Request access')
})

it('shows Beijing dates and distinguishes sent, received and attributed bytes by day, month and role', async () => {
  await open(idle)
  expect(field('today').findAll('td').map(item => item.text())).toEqual(['7 B', '1.00 KiB', '1.01 KiB'])
  expect(field('month').findAll('td').map(item => item.text())).toEqual(['2.00 KiB', '3.00 KiB', '3.00 KiB'])
  expect(field('today').findAll('td')[2]!.attributes('title')).toBe('1031 B')
  expect(wrapper.get('details').text()).toContain('2024-01-01 08:00:00')
  expect(wrapper.get('details').text()).toContain('Ongoing')
  const site = wrapper.get('details').findAll('tbody tr')[1]!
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

it('labels the probe at the site separately from the local probe in both languages', async () => {
  wrapper = mount(RelayPreview, { props: { streams: active.streams, sample: preview } })
  expect(wrapper.text()).toContain('Site probe connected')
  setLanguage('zh')
  await flushPromises()
  expect(wrapper.text()).toContain('现场探针已连接')
  await wrapper.setProps({ sample: { ...preview, status: { ...preview.status, connected: false } } })
  expect(wrapper.text()).toContain('现场探针已断开')
  setLanguage('en')
  await flushPromises()
  expect(wrapper.text()).toContain('Site probe disconnected')
})

it('spreads isolated points over the chart without drawing lines across skipped samples or nulls', async () => {
  const sample = (i: number, value: number | null, dropped = 100) => ({
    ...preview, ts: preview.ts + i, superwatch: { values: [value], dropped },
  })
  wrapper = mount(RelayPreview, { props: { streams: active.streams, sample: sample(0, 1) } })
  const dots = () => wrapper.findAll('circle').map(point => Number(point.attributes('cx')))
  const path = () => wrapper.get('path').attributes('d')
  expect(dots()).toEqual([110])
  await wrapper.setProps({ sample: sample(1, 2) })
  await wrapper.setProps({ sample: sample(2, 5) })
  expect(dots()).toEqual([4, 110, 216])
  expect(path()).not.toContain('L')
  await wrapper.setProps({ sample: sample(3, null, 0) })
  await wrapper.setProps({ sample: sample(4, 3, 0) })
  expect(dots()).toHaveLength(4)
  expect(path()).not.toContain('L')
  await wrapper.setProps({ sample: sample(5, 4, 0) })
  expect(dots()).toHaveLength(3)
  expect(path().match(/L/g)).toHaveLength(1)
})

it('plots real distinct samples, breaks on missing data, and does not duplicate the RTT tail', async () => {
  wrapper = mount(RelayPreview, { props: { streams: active.streams, sample: preview } })
  const path = () => wrapper.get('path').attributes('d')
  const initial = path()
  expect(wrapper.findAll('[data-testid="relay-channel"]')[1]!.text()).toContain('—')
  await wrapper.setProps({ sample: { ...preview } })
  expect(path()).toBe(initial)
  await wrapper.setProps({ sample: { ...preview, ts: preview.ts + 1, superwatch: { values: [3, 2], dropped: 0 } } })
  expect(path()).toContain('L')
  await wrapper.setProps({ sample: { ...preview, ts: preview.ts + 2, superwatch: { values: [null, 0], dropped: 1 } } })
  expect(path()).not.toContain('NaN')
  expect(field('rtt-tail').text()).toBe(preview.rtt!.text)
  await wrapper.setProps({ streams: ['status'] })
  expect(wrapper.find('pre').exists()).toBe(false)
  expect(wrapper.find('svg').exists()).toBe(false)
})
