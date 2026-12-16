import { expect, it } from 'vitest'
import { displayError, requestError } from './requestError'
import { setLanguage } from '../composables/useLanguage'

const attach = 'Multiplex target status 5; target access failed. Check target power and the debug connection. (opcode 0x13)'

it('distinguishes missing and ambiguous FLM metadata from actual RAM exhaustion', () => {
  const unknown = requestError({ detail: 'No exact target RAM workspace for chip.FLM' }, 422, '')
  expect(unknown).toContain('无法确认 chip.FLM')
  expect(unknown).toContain('FLM_RAM_UNKNOWN')
  expect(displayError('Ambiguous target RAM workspace for chip.FLM')).toContain('多个可用的 RAM')
  const failure = 'FLM does not fit in target RAM [0x20000000, 0x20000800): 2048 bytes available, 2312 required (image 1032, page buffer 256, stack 1024, alignment 0)'
  expect(displayError(failure)).toContain('需要 2312 字节 RAM，所选区域只有 2048 字节')
  try {
    setLanguage('en')
    expect(displayError(failure)).toContain('needs 2312 bytes')
  } finally { setLanguage('zh') }
})

it('explains the released desktop and remote attach failures with the original diagnostic numbers', () => {
  const expected = requestError({ detail: attach }, 500, '/api/device/connect')
  expect(expected).toContain('下载器已响应')
  expect(expected).toContain('SWDIO')
  expect(expected).toContain('MUX 5 · 0x13 · HTTP 500')
  expect(expected).not.toContain('Multiplex target')
  expect(displayError(new Error('Runtime HTTP 500: ' + JSON.stringify({ detail: attach })))).toBe(expected)
  expect(displayError(expected)).toBe(expected)
  const job = requestError({ detail: { code: 'CONNECT_FAIL', message: attach, job_id: 'job-123' } }, 500, '')
  expect(job).toContain('SWDIO')
  expect(job).toContain('CONNECT_FAIL · job-123')
  try {
    setLanguage('en')
    expect(displayError(attach)).toContain('connect to the chip over SWD')
  } finally { setLanguage('zh') }
})

it('keeps the flash receipt and distinguishes generic detail 7 from a reset stage', () => {
  const receipt = 'record=0x2, detail=7, address=0x08000000'
  const failure = attach.replace('0x13', '0x1C') + '; ' + receipt
  const message = displayError(failure)
  expect(message).toContain('未报告具体失败步骤')
  expect(message).toContain('勿重复烧录')
  expect(message).toContain('MUX 5 · 0x1C · ' + receipt)
  expect(message).not.toMatch(/SYSRESETREQ|VECTRESET|超时/)
  const stage = 'FLM 准备复位 VECTRESET [7] 等待 S_HALT 超时'
  const detailed = displayError(failure.replace('; record=', ' · ' + stage + '; record=').replace('detail=7', 'detail=131079'))
  expect(detailed).toContain(stage)
  expect(detailed).toContain('detail=131079')
  expect(detailed).not.toContain('未报告具体失败步骤')
})

it('distinguishes memory read, busy, unconfirmed write, and access denied', () => {
  const read = displayError('读取目标内存 0x20000120（64 字节）失败。 Multiplex target status 5; target access failed. (opcode 0x16)')
  expect(read).toContain('0x20000120 / 64 字节')
  expect(read).toContain('0x16')
  expect(displayError(attach.replace('0x13', '0x12'))).toContain('不要重复')
  expect(displayError('Multiplex target busy or access preparation incomplete (status 6); retry explicitly (opcode 0x13)')).toContain('MUX 6')
  expect(displayError('[WinError 5] Access denied')).toContain('权限')
  expect(displayError('Multiplex command timed out; outcome unknown, no replay (opcode=0x12, request=716, epoch=31)')).toContain('0x12 · 716/31')
  expect(displayError('OUTCOME_UNKNOWN')).toContain('不要重复')
  expect(displayError('FLASH_VERIFY_FAIL')).toContain('烧录校验失败')
  expect(displayError('SuperWatch target read failed continuously (status 5); no valid sample for 9.5s.')).toContain('9.5 秒')
})

it('keeps validation fields, hints, unknown codes and busy owners without dumping JSON', () => {
  const value = requestError({ detail: [{ loc: ['body', 'address'], msg: 'out of range', code: 'VALID_42', hint: '核对范围' }] }, 422, 'MKLink')
  expect(value).toContain('body.address')
  expect(value).toContain('核对范围')
  expect(value).toContain('VALID_42')
  expect(requestError({ detail: { code: 'PROBE_BUSY', conflict_owner: 'owner:superwatch' } }, 409, 'MKLink')).toContain('停止 SuperWatch')
  expect(displayError('HTTP 504')).toContain('超时')
  expect(displayError('Failed to fetch')).toContain('后台')
  expect(displayError('AXF content changed')).toContain('板上程序')
  expect(displayError('RTT control block was not found')).toContain('控制块')
  expect(displayError('新建文件失败，请检查目录。')).toBe('新建文件失败，请检查目录。')
  expect(displayError(null)).toBe('')
})

it('names the acquisition holding a nested configuration request', () => {
  const value = requestError({ detail: { detail: { busy: ['rtt', 'superwatch'] } } }, 409, 'MKLink')
  expect(value).toContain('RTT')
  expect(value).toContain('SuperWatch')
})
