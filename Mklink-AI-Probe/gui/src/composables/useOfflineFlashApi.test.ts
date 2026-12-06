import { afterEach, describe, expect, it, vi } from 'vitest'
import { useOfflineFlashApi } from './useOfflineFlashApi'

describe('useOfflineFlashApi', () => {
  it('bypasses display metadata caching only for an explicit refresh', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => Promise.resolve(new Response('{}'))))
    await useOfflineFlashApi().getStatus('probe a')
    expect(fetch).toHaveBeenLastCalledWith('/api/offline-download/status?probe=probe+a', expect.anything())
    await useOfflineFlashApi().getStatus('probe a', true)
    expect(fetch).toHaveBeenLastCalledWith('/api/offline-download/status?probe=probe+a&refresh=true', expect.anything())
  })
  it('uploads the actual HPM image bytes and selected board for preview', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response('{}'))
    vi.stubGlobal('fetch', fetchMock)
    const file = new File(['xy'], 'edge.bin')
    const config = { model: 'V4', task_format: 'hpm_v1', board: 'hpm5301evklite' }
    await useOfflineFlashApi().preview(config as never, [file])
    const [route, request] = fetchMock.mock.calls[0]
    expect(route).toBe('/api/offline-download/preview-images')
    expect(JSON.parse(request.body.get('config_json'))).toEqual(config)
    expect(await request.body.get('firmware_files').text()).toBe('xy')
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('explains history repair while retaining uncertainty and never replaying', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { reason: 'job_history_invalid', message: 'invalid UTF-8' },
    }), { status: 503 })))
    const error = await useOfflineFlashApi().deploymentStatus('old-request').catch(value => value)
    expect(error.message).toContain('先备份异常记录')
    expect(error.message).toContain('不代表旧任务未执行')
    expect(error.notStarted).toBe(false)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('preserves structured probe conflict details as an actionable Chinese error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: {
        code: 'PROBE_BUSY',
        resource: 'mklink_bridge',
        conflict_owner: 'user:dashboard:superwatch',
      },
    }), { status: 409, statusText: 'Conflict' })))

    const error = await useOfflineFlashApi().preview({} as never).catch(value => value)

    expect(error).toBeInstanceOf(Error)
    expect(error.message).toBe('探针正在执行 SuperWatch 的操作，请等待操作完成。')
  })

  it('keeps the recovery location visible without replaying deployment', async () => {
    const message = 'Offline rollback incomplete. Recovery files retained at: retained-fixture/backup'
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { code: 'OFFLINE_RECOVERY_REQUIRED', message, recovery_directory: 'retained-fixture/backup' },
    }), { status: 500 })))
    await expect(useOfflineFlashApi().deploy({} as never, [], [])).rejects.toThrow(message)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('preserves definite rejection metadata and sends the matching receipt header', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'invalid inputs' }), {
      status: 422, headers: { 'X-MKLink-Submission': 'not-started' },
    })))
    const error = await useOfflineFlashApi().deploy({} as never, [], [], 'receipt').catch(value => value)
    expect(error.notStarted).toBe(true)
    expect(error.message).toContain('request_id=receipt')
    const options = vi.mocked(fetch).mock.calls[0][1]!
    expect(new Headers(options.headers).get('X-MKLink-Request-Id')).toBe('receipt')
  })

  it.each(['hpm_v1', 'mkp_v1'] as const)('submits a named .MKP with its deployment type %s', async format => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: 'completed', lines: [] }))))
    await useOfflineFlashApi().trigger('V4', 'Line A/Demo.MKP', undefined, undefined, {}, undefined, 123, format)
    const options = vi.mocked(fetch).mock.calls[0][1]!
    expect(JSON.parse(String(options.body))).toMatchObject({ script_name: 'Line A/Demo.MKP', package_crc: 123, task_format: format })
  })

  it('delivers offline trigger lines before resolving the final result', async () => {
    const encoder = new TextEncoder()
    let finish: (() => void) | undefined
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('{"type":"line","line":"erase started"}\n'))
        finish = () => {
          controller.enqueue(encoder.encode(
            '{"type":"result","result":{"status":"completed","lines":["erase started"]}}\n',
          ))
          controller.close()
        }
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, {
      status: 200,
      headers: { 'Content-Type': 'application/x-ndjson' },
    })))
    const lines: string[] = []
    let resolved = false

    const pending = useOfflineFlashApi()
      .trigger('V4', 'factory-download.py', line => lines.push(line))
      .then(result => {
        resolved = true
        return result
      })
    await vi.waitFor(() => expect(lines).toEqual(['erase started']))
    expect(resolved).toBe(false)
    finish?.()

    await expect(pending).resolves.toEqual({
      status: 'completed',
      lines: ['erase started'],
    })
    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining('/api/offline-download/trigger'),
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ model: 'V4', script_name: 'factory-download.py' }),
      }),
    )
  })
})


describe('deployment journal client', () => {
  afterEach(() => vi.unstubAllGlobals())
  it('keeps the caller identifier on a lost response and never retries', async () => {
    const send = vi.fn().mockRejectedValue(new Error('response lost'))
    vi.stubGlobal('fetch', send)
    await expect(useOfflineFlashApi().deploy({} as never, [], [], 'original-request'))
      .rejects.toThrow('request_id=original-request')
    expect(send).toHaveBeenCalledTimes(1)
    expect((send.mock.calls[0][1].body as FormData).get('request_id')).toBe('original-request')
  })
  it('queries retained jobs without a deployment POST', async () => {
    const job = { action: 'offline_deploy', request_id: 'original-request', state: 'unknown' }
    const send = vi.fn().mockResolvedValue(new Response(JSON.stringify({ jobs: [job] })))
    vi.stubGlobal('fetch', send)
    expect(await useOfflineFlashApi().deploymentStatus('original-request')).toEqual(job)
    expect(send).toHaveBeenCalledExactlyOnceWith('/api/runtime/jobs/')
  })
})
