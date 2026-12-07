import fs from 'node:fs'
import { expect, it, vi } from 'vitest'

it('keeps standalone CLI playback in its original canvas and isolates the target controls', () => {
  vi.useFakeTimers()
  vi.stubGlobal('CONFIG', { mode: 'SuperWatch', lang: 'en', maxPoints: 100 })
  vi.stubGlobal('t', (key: string) => key)
  vi.stubGlobal('applyI18n', () => {})
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} })
  const fetch = vi.fn(async () => ({ json: async () => ({ state: 'stopped' }) }))
  vi.stubGlobal('fetch', fetch)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(new Proxy({}, { get: (_, key) =>
    key === 'measureText' ? () => ({ width: 10 }) : key === 'createLinearGradient' ? () => ({ addColorStop() {} }) : () => {},
  }) as any)
  document.body.innerHTML = fs.readFileSync('../mklink/_rtt_viewer_template.html', 'utf8').replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, '').replace(/<link\b[^>]*>/g, '')
  try {
    new Function(fs.readFileSync('../mklink/static/rtt_viewer.js', 'utf8') + '\nwindow.__standaloneProbe = {processPoint, applyChannelMetadata, fields: () => FIELDS};').call(window)
    const api = (window as any).__waveformViewers.SuperWatch
    const probe = (window as any).__standaloneProbe
    const canvas = document.querySelector('#chart')
    const control = vi.fn()
    const channels = ['log', 'log.field', 'state'].map((name, i) => ({ name, points: [[0, i], [5, i + 1]] }))
    api.beginReplay({ duration: 10, channels }, control)
    api.setReplayPosition(5, false, true)
    api.renderReplayView({ channels })
    probe.processPoint({ _t: 100, live: 99 })
    probe.applyChannelMetadata({ nextLive: { type: 'float' } })
    expect(Object.keys(probe.fields())).toEqual(['log', 'log.field', 'state'])
    expect(probe.fields().log.ringBuf.count).toBe(2)
    const calls = fetch.mock.calls.length
    const plot = (name: string) => document.querySelector<HTMLButtonElement>(`.replay-split-channel[data-name="${name}"]`)!
    plot('log.field').click()
    plot('state').click()
    expect(document.querySelector<HTMLElement>('#chart-wrap')!.style.minHeight).toBe('390px')
    expect(plot('log.field').textContent).toBe('Merge plot')
    plot('log.field').click()
    expect(document.querySelector<HTMLElement>('#chart-wrap')!.style.minHeight).toBe('260px')
    const select = document.querySelector<HTMLSelectElement>('.replay-group[data-name="log"]')!
    const shared = Array.from(select.options).find(option => option.text === 'state')!
    select.value = shared.value
    select.dispatchEvent(new Event('change', { bubbles: true }))
    expect(document.querySelector('.replay-group[data-name="log"] option[selected]')?.textContent).toBe('state')
    expect(control).not.toHaveBeenCalled()
    ;(document.querySelector('#btn-start') as HTMLButtonElement).click()
    ;(document.querySelector('#btn-pause') as HTMLButtonElement).click()
    ;(document.querySelector('#btn-stop') as HTMLButtonElement).click()
    expect(control.mock.calls.map(call => call[0])).toEqual(['play', 'toggle', 'stop'])
    expect(fetch).toHaveBeenCalledTimes(calls)
    expect(document.querySelector('#chart')).toBe(canvas)
    api.endReplay()
    expect(Object.keys(probe.fields())).toContain('nextLive')
  } finally {
    vi.clearAllTimers(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); document.body.innerHTML = ''
  }
})
