import { describe, expect, it } from 'vitest'
import { hpmIspOutput, hpmIspConnection } from './hpmIspOutput'

const event = (name: string, values = {}) => 'HPM_ISP ' + JSON.stringify({
  schema: 1, event: name, cycle: 1, completed: 0, total: 10, code: 0, ...values,
})

describe('ISP LCD output', () => {
  it('distinguishes two images from rounds and preserves connection until a real disconnect', () => {
    const images = [event('image_begin', { image_first: 1, image_last: 1, image_total: 2 }),
      event('progress', { progress: 45 }), event('image_done'),
      event('image_begin', { image_first: 2, image_last: 2, image_total: 2 }), event('image_done')]
    for (const line of images) expect(hpmIspConnection('connected', line)).toBe('connected')
    expect(hpmIspConnection('cycle_done', event('reset_wait'))).toBe('connected')
    expect(hpmIspOutput([event('connected'), ...images, event('cycle_done', { completed: 1 }),
      event('reset_wait'), event('waiting', { stage: 'reconnect', cycle: 2 })]))
      .toEqual(['ISP connected', 'ISP BIN 1/2', 'ISP BIN 2/2', 'ISP done 1/10',
        'ISP reset; wait ROM', 'ISP next 2/10: reconnect'])
    expect(hpmIspOutput([event('image_begin', { image_first: 1, image_last: 2, image_total: 2 }),
      'ISP BIN 1-2/2'])).toEqual(['ISP BIN 1-2/2'])
    expect(hpmIspOutput([event('image_begin', { image_first: 0, image_last: 1, image_total: 2 }),
      event('image_begin', { image_first: 2, image_last: 1, image_total: 2 })])).toEqual([])
  })
  it('shows OTP reasons matching the LCD instead of a misleading baud error', () => {
    expect(hpmIspOutput([event('result', { code: -12, otp_reason: 'geometry_mismatch' }),
      'ISP OTP: OTP layout unsupported', 'USART ISP Baud not supported']))
      .toEqual(['ISP OTP: OTP layout unsupported'])
    expect(hpmIspOutput([event('result', { code: -3, otp_reason: 'write_outcome_unknown' }),
      'ISP OTP: Write uncertain; check OTP', 'Timeout', 'USART ISP timeout']))
      .toEqual(['ISP OTP: Write uncertain; check OTP', 'Timeout'])
  })
  it('keeps the completed round connected until firmware detects disconnect', () => {
    let state = hpmIspConnection('idle', event('waiting'))
    state = hpmIspConnection(state, event('connected'))
    state = hpmIspConnection(state, event('cycle_done', { completed: 1 }))
    expect(state).toBe('connected')
    state = hpmIspConnection(state, event('waiting', { stage: 'reconnect', cycle: 2 }))
    expect(state).toBe('connected')
    expect(hpmIspConnection('connected', event('waiting', { stage: 'reconnect' }))).toBe('connected')
    expect(hpmIspConnection('idle', event('waiting', { stage: 'reconnect' }))).toBe('waiting')
    expect(hpmIspConnection(state, 'HPM_ISP broken')).toBe('connected')
    state = hpmIspConnection(state, event('disconnected'))
    expect(state).toBe('waiting')
    state = hpmIspConnection(state, event('connected'))
    expect(state).toBe('connected')
    expect(hpmIspConnection(state, event('result'))).toBe('idle')
    expect(hpmIspOutput([event('disconnected'), 'ISP disconnected'])).toEqual(['ISP disconnected'])
  })
  it('requires a reported disconnect to leave the online state and accepts the same board on reconnect', () => {
    const uuid = '00112233445566778899aabbccddeeff'
    let state = hpmIspConnection('idle', event('connected', { uuid }))
    for (const line of [event('waiting'), event('progress'), event('waiting', { stage: 'reconnect' }), 'Timeout']) {
      state = hpmIspConnection(state, line)
      expect(state).toBe('connected')
    }
    state = hpmIspConnection(state, event('disconnected'))
    expect(state).toBe('waiting')
    expect(hpmIspConnection(state, event('connected', { uuid }))).toBe('connected')
  })

  it('matches LCD messages across rounds without script or protocol dumps', () => {
    expect(hpmIspOutput([
      'import hpm', 'rc = hpm.isp_program("job", 10)',
      event('waiting'), event('connected'), event('progress'),
      event('cycle_done', { completed: 1 }),
      event('waiting', { cycle: 2, completed: 1 }), event('connected'),
      event('result', { cycle: 10, completed: 10 }),
    ])).toEqual(['ISP waiting 1/10', 'ISP connected', 'ISP done 1/10',
      'ISP waiting 2/10', 'ISP connected', 'ISP OK 10/10'])
  })

  it('renders a timeout reason for structured events and legacy scripts', () => {
    expect(hpmIspOutput([event('connected'), 'ISP connected',
      event('result', { code: -3, completed: 2 }), 'ISP error -3 (2/10)',
      'USART ISP failed: -3'])).toEqual(['ISP connected', 'ISP: timeout'])
  })

  it.each([
    [-1, 'Invalid settings'], [-2, 'UART I/O error'], [-3, 'timeout'],
    [-4, 'Invalid UART frame'], [-5, 'CRC mismatch'], [-6, 'ROM aborted transfer'],
    [-7, 'ROM rejected command'], [-8, 'Cancelled'], [-9, 'Device busy'],
    [-10, 'BIN file error'], [-11, 'BIN address conflict'], [-12, 'Baud not supported'],
    [-999, 'Unknown ISP error'],
  ])('describes result %s without exposing its numeric code', (code, reason) => {
    expect(hpmIspOutput([event('result', { code })])).toEqual([`ISP: ${reason}`])
  })

  it('keeps firmware timeout stages, recovery hints and script configuration failures', () => {
    const lines = ['ISP reconnect timeout', 'Reconnect target', 'ISP write timeout',
      'Check UART/BOOT/power', 'ISP config: Invalid settings', 'ISP: Cancelled']
    expect(hpmIspOutput(lines)).toEqual(lines)
  })

  it('accepts readable SD script errors and preserves cancellation', () => {
    expect(hpmIspOutput(['USART ISP timeout', 'USART ISP cancelled',
      'USART ISP config: Invalid settings', 'USART ISP unknown error']))
      .toEqual(['ISP: timeout', 'ISP: Cancelled', 'ISP config: Invalid settings', 'ISP: Unknown ISP error'])
  })

  it('keeps the duration compatibility error while filtering its script source', () => {
    const message = 'Upgrade HPMLINK firmware for configurable beep duration'
    expect(hpmIspOutput([`print("USART ISP config: ${message}")`, `USART ISP config: ${message}`]))
      .toEqual(['ISP config: Beep duration unsupported'])
    expect(hpmIspOutput(['Upgrade HPMLINK firmware: USART ISP API v1 required', 'USART ISP API v1 required']))
      .toEqual(['USART ISP API v1 required'])
  })

  it.each(['HPM_ISP broken', 'HPM_ISP null', event('result', { code: '0' }),
    event('waiting', { cycle: '<script>' }), event('result', { schema: 2 }),
    'print("ISP connected")', 'print(isp_label, "timeout")', 'ISP: untrusted arbitrary text',
    'ISP arbitrary timeout'])('ignores malformed or non-display text: %s', line => {
    expect(hpmIspOutput([line])).toEqual([])
  })
})
