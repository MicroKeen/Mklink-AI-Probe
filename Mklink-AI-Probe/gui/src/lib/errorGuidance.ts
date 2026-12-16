import { tr } from '../composables/useLanguage'

const specific: [RegExp, string, string, string][] = [
  [/^Other clients subscribe to this acquisition/i, 'SHARED', '其他窗口或应用也在使用本次采集。请在后台设置中查看“会话与采集”，与使用者确认后再停止。', 'Other clients are using this capture. Check Sessions and captures before stopping it.'],
  [/^(?:Probe not connected|No probe selected)\.?$/i, 'PROBE', '尚未连接下载器。请检查 USB 连接，刷新设备列表并选择下载器。', 'Check the USB cable, refresh the probe list and select a probe.'],
  [/^MKLINK_DAP_NOT_FOUND$/, 'MKLINK_DAP_NOT_FOUND', '未找到所选下载器。请检查 USB 连接，刷新设备列表并重新选择。', 'Check the USB connection and refresh the probe list.'],
  [/^Connection lost; transport requires explicit recovery/i, 'LINK', '与下载器的连接已中断。请检查 USB 连接，确认设备和任务状态后手动重新连接。', 'Probe connection lost. Check USB and device state, then reconnect manually.'],
  [/^(?:RTT control block (?:was )?not found|RTT control block has (?:no active|an invalid)|RTT signature found but control block validation failed)/i, 'RTT', '没有找到可用的 RTT 通道。请确认板上程序已启用 RTT，并核对控制块地址和通道号。', 'No usable RTT channel. Check RTT initialization, control block address and channel number.'],
  [/^(?:Capacity confirmation timed out|Capacity recovery failed|Stream worker failed|binary stream WebSocket error)/i, 'STREAM', '波形显示通道未正常响应。请重新打开当前视图，并单独核对采集是否仍在运行。', 'The waveform view stopped responding. Reload this view and check capture status separately.'],
  [/^Serial write was incomplete/i, 'UART TX', '串口只发送了部分数据。请先核对接收端状态，避免重复发送指令。', 'Serial transmission was incomplete. Check the receiver before repeating a command.'],
  [/^invalid profile$/i, 'PROFILE', '所选配置无效。请检查设备和参数，重新选择匹配的配置。', 'Check the selected device and settings and select a matching profile.'],
  [/^SuperWatch received no valid samples before timeout/i, 'SuperWatch', '等待采样超时。请确认目标板已连接，核对采集变量和采样间隔。', 'No samples arrived in time. Check the board connection, selected variables and sampling interval.'],
  [/^VOFA interval is invalid/i, 'VOFA', 'VOFA+ 采样间隔无效。请输入有效的采样间隔，注意单位为秒。', 'Enter a valid VOFA+ sampling interval in seconds.'],
  [/^(?:Device (?:is )?not connected|No device instance|Not connected|Connect the target first)\.?$/i, 'DEVICE', '尚未连接目标芯片。请先选择下载器并连接目标板。', 'Select a probe and connect the target board first.'],
  [/^(?:No DWARF info (?:loaded|found)|No AXF (?:path set|selected|loaded)|No symbol catalog loaded)/i, 'AXF', '尚未加载变量信息。请打开与板上程序一致、含调试信息的 AXF 或 ELF 文件。', 'Open the AXF or ELF file with debug symbols for the running program.'],
  [/^(?:AXF (?:content )?changed|Symbol source changed|Symbols changed; reconnect|Symbol catalog changed)/i, 'AXF', '变量地址可能已变化。请核对板上程序和 AXF 文件，重新加载符号并重新连接使用旧符号的会话。', 'Symbol addresses may have changed. Check the image, reload its symbols and reconnect sessions using the old layout.'],
  [/^(?:Another shared operation|A client is attaching|Wait for the attaching client|Device connection is changing)/i, 'BUSY', '下载器正在处理其他操作。请等待当前任务或连接切换结束。', 'The probe is processing another request. Wait for the operation or connection change to finish.'],
  [/^(?:Target binding lost|Profile AP binding is unavailable|Target binding is unconfirmed)/i, 'TARGET', '目标芯片的连接已失效。请核对所选下载器和目标板，再重新连接。', 'The target connection is no longer valid. Check the selected probe and board, then reconnect.'],
  [/^(?:offline|Failed to fetch|Load failed|NetworkError when attempting to fetch resource|Event stream connection failed)\.?$/i, 'NETWORK', '无法从后台取得结果。请检查后台和网络连接。若已提交写入或烧录，请先核对结果，勿重复提交。', 'No response from the backend. Check the service and network. Verify any submitted write or flash job before resubmitting.'],
  [/^(?:RTT is not running|RTT channel is not active)\.?$/i, 'RTT', 'RTT 通道尚未启动。请核对通道和控制块地址，再开始采集。', 'Check the RTT channel and control block address and start capture.'],
  [/^(?:Serial port is closed|Port is not open)\.?$/i, 'UART', '串口未打开或已断开。请确认所选串口仍在设备列表中，再打开该端口。', 'The serial port is closed. Check the port list and open the selected port.'],
]

/** Translate both current replies and messages from older local/remote backends.
 * Only presentation changes here. Never use translated text for admission or retry. */
export function explainFailure(raw: string, http = 0): string {
  if (!raw || /【(?:故障码|Code) /.test(raw)) return raw
  const diagnostic = (message: string, code: string) =>
    message + '【' + tr('故障码 ', 'Code ') + [code, http && 'HTTP ' + http].filter(Boolean).join(' · ') + '】'
  const ram = raw.match(/^(No exact|Ambiguous) target RAM workspace for (.+)$/)
  if (ram) {
    if (ram[1] === 'Ambiguous') return diagnostic(tr(
      `${ram[2]} 有多个可用的 RAM 区域。请在固件下方选择与目标内核和 RAM 地址对应的器件包算法。`,
      `Several RAM regions match ${ram[2]}. Select the Pack algorithm for the intended core and RAM address.`), 'FLM_RAM_AMBIGUOUS')
    return diagnostic(tr(
      `无法确认 ${ram[2]} 在芯片上能使用哪段 RAM。请核对完整芯片型号，安装对应器件包并重新选择烧录算法。`,
      `Cannot determine the RAM region for ${ram[2]}. Check the exact chip, install its device Pack and reselect the algorithm.`), 'FLM_RAM_UNKNOWN')
  }
  const size = raw.match(/FLM does not fit in target RAM .*? (\d+) bytes available, (\d+) required/)
  if (size) return diagnostic(tr(
    `烧录算法需要 ${size[2]} 字节 RAM，所选区域只有 ${size[1]} 字节。请核对芯片型号，选择占用更小的算法或器件包提供的更大 RAM 区域。`,
    `The flash algorithm needs ${size[2]} bytes of RAM. This region has ${size[1]} bytes. Check the chip and select a smaller algorithm or a larger Pack RAM region.`), 'FLM_RAM_SIZE')
  const timedOut = raw.match(/Multiplex .*?timed out; outcome unknown.*?opcode=(0x[\da-f]+), request=(\d+), epoch=(\d+)/i)
  if (timedOut) return diagnostic(tr('下载器没有及时回复。请检查 USB 连接，先核对设备状态和原任务记录，不要重复写入或复位。',
    'The probe timed out. Check USB, device state and the original job before another write or reset.'), 'MUX TIMEOUT · ' + timedOut[1] + ' · ' + timedOut[2] + '/' + timedOut[3])
  const cdc = raw.match(/CDC (?:queued )?(read|write) failed.*?(WinError \d+|errno \d+)/i)
  if (cdc) return diagnostic(tr('与下载器的 USB 通信中断。请检查 USB 连接和串口是否仍在设备列表中，重新连接前先核对任务结果。',
    'USB communication with the probe failed. Check the USB cable and port list. Verify the job result before reconnecting.'), 'CDC ' + cdc[1] + ' · ' + cdc[2])
  const rtt = raw.match(/(RTT|SystemView) target read failed \(status (\d+)\)/i)
  if (rtt) return diagnostic(tr(`无法读取 ${rtt[1]} 数据。请检查目标板供电、调试连接和控制块地址。`,
    `Cannot read ${rtt[1]} data. Check target power, wiring and the control block address.`), rtt[1] + ' ' + rtt[2])
  const opcode = raw.match(/\bopcode\s+(0x[\da-f]+)/i)?.[1]
  const mux = raw.match(/\bMultiplex target(?: busy or access preparation incomplete \()?\s*status\s+(\d+)/i)
  const watch = raw.match(/SuperWatch target read failed(?: continuously)? \(status (\d+)\)/i)
  if (watch) {
    const seconds = raw.match(/no valid sample for ([\d.]+)s/i)?.[1]
    const reason = seconds
      ? tr(`SuperWatch 已停止采集，连续 ${seconds} 秒没有读到有效数据。`, `SuperWatch stopped after ${seconds} s without a valid sample. `)
      : tr('SuperWatch 读取目标芯片失败，采集已停止。', 'SuperWatch could not read the target and stopped. ')
    return diagnostic(reason + tr('请检查目标板供电和调试接线。确认 AXF 或 ELF 文件与板上程序一致，再降低调试频率或只选一个变量试采。',
      'Check board power, debug wiring and that the symbols match the running program. Try a lower debug clock or one variable.'), 'SuperWatch ' + watch[1])
  }
  if (/DAP changed the target; (SuperWatch|restart capture)/.test(raw)) {
    return diagnostic(tr('调试器改变了芯片状态，原采集已失效。请在调试结束后核对板上程序，再重新开始采集。',
      'The debugger changed the target. After debugging, check the running program and start capture again.'), 'DAP 7')
  }
  if (/MCU reset recovery timed out; SuperWatch/i.test(raw)) {
    return diagnostic(tr('芯片复位后 5 秒内未恢复读取。请检查供电和调试连接，确认程序已启动。系统没有再次复位芯片。',
      'The chip did not respond after reset. Check power, debug wiring and startup. No second reset was sent.'), 'RESET 8')
  }
  if (mux) {
    const status = Number(mux[1])
    const code = ['MUX ' + status, opcode].filter(Boolean).join(' · ')
    if (/Profile AP binding is unconfirmed/i.test(raw)) {
      return diagnostic(tr('芯片调试端口的连接状态不明。请先核对芯片状态，再重新连接。已提交的写入请勿重复执行。',
        'Target port binding is unconfirmed. Check target state before reconnecting. Do not repeat submitted writes.'), code)
    }
    if (status === 5 && opcode === '0x13') {
      return diagnostic(tr('下载器已响应，但未能通过 SWD 连接目标芯片。请检查目标板供电、共地和 SWDIO、SWCLK 接线，再降低 SWD 频率尝试连接。',
        'The probe responded but could not connect to the chip over SWD. Check board power, common ground, SWDIO and SWCLK. Try a lower SWD clock.'), code)
    }
    if (status === 5 && opcode?.toLowerCase() === '0x1c') {
      const receipt = raw.match(/\brecord=0x[\da-f]+, detail=(\d+), address=0x[\da-f]{8}\b/i)
      if (receipt) {
        const reason = receipt[1] === '7'
          ? tr('烧录时无法访问目标芯片，下载器未报告具体失败步骤。', 'The probe could not access the target during programming. It did not report which step failed. ')
          : tr('烧录任务失败。', 'The programming job failed. ')
        const stage = raw.match(/FLM 准备复位 VECTRESET \[\d+\][^;]*/)?.[0]
        return diagnostic(reason + tr('请检查供电、调试接线和芯片型号。写入可能已经执行，先核对板上内容和任务记录，勿重复烧录。',
          'Check power, debug wiring and the selected chip. A write may have run. Verify the board contents and job history before retrying.'),
        [code, stage, receipt[0]].filter(Boolean).join(' · '))
      }
    }
    if (status === 5 && (opcode === '0x11' || opcode === '0x16')) {
      const address = raw.match(/0x[\da-f]{8}\b/i)?.[0] || ''
      const bytes = raw.match(/(\d+)\s*(?:字节|bytes)/i)?.[1]
      const where = [address, bytes && tr(bytes + ' 字节', bytes + ' bytes')].filter(Boolean).join(' / ')
      return diagnostic(tr(`读取目标内存${where ? ' ' + where : ''}失败。请检查供电和调试接线，核对地址与读宽，再对照一个已知可读的 RAM 地址。`,
        `Target memory read failed${where ? ' at ' + where : ''}. Check power, wiring, address and access width. Test a known readable RAM address.`), code)
    }
    if (status === 2) return diagnostic(tr('下载器未接受这组参数。请核对所选通道、地址、数据长度及固件版本。',
      'The probe rejected the parameters. Check channel, address, length and firmware version.'), code)
    if (status === 6) return diagnostic(tr('目标芯片暂时无法访问。请检查是否有调试或下载任务正在运行，等设备空闲后再操作。系统没有自动重试。',
      'Target access is not ready. Check for active debug or download tasks. No automatic retry was made.'), code)
    if (status === 5 && (opcode === '0x12' || /outcome|unknown|未确认|结果不明/i.test(raw))) {
      return diagnostic(tr('访问目标芯片失败。已提交的写入或复位可能已经执行，请先核对设备状态和任务记录，不要重复操作。',
        'Target access failed. A write or reset may already have run. Check device state and job history before doing anything else.'), code)
    }
    if (status === 5) return diagnostic(tr('下载器无法访问目标芯片。请检查目标板供电、调试接线和调试频率。',
      'The probe cannot access the target. Check board power, debug wiring and the debug clock.'), code)
  }
  if (opcode && /Sleep access or restoration/.test(raw)) return diagnostic(tr(
    '低功耗访问或芯片状态恢复结果不明。请先检查芯片运行状态，切勿重复写入。',
    'Sleep access or state restoration is unconfirmed. Check the chip state and do not repeat writes.'), 'MUX ' + opcode)
  if (/\b(?:OUTCOME_UNKNOWN|UNKNOWN_OUTCOME)\b|outcome (?:is |may be )?unknown|unknown (?:result|outcome)|result unknown/i.test(raw)) {
    const note = tr('操作结果尚未确认。请先核对原任务记录和设备状态，不要重复写入、烧录或复位。', 'The result is unknown. Check the original job and device state. Do not repeat writes, flashing or resets.')
    return /不要重复|切勿|The result is unknown\. Check/i.test(raw) ? raw : note + ' ' + raw
  }
  if (/could not open port|Unable to connect to MKLink CDC port/i.test(raw) && !/串口|Check the port/i.test(raw)) {
    return tr('无法打开串口。请核对端口号，关闭占用该串口的程序，再检查 USB 连接。', 'Check the port name, close other programs using it and check USB. ') + raw
  }
  if (/^(?:(?:second|late) channel )?allocation failed/i.test(raw)) {
    return tr('无法分配波形缓存，可能是可用内存不足。请减小缓存点数。', 'Reduce the buffer size and check available memory. ') + raw
  }
  for (const [pattern, code, zh, en] of specific) {
    if (pattern.test(raw)) return diagnostic(tr(zh, en), code)
  }
  return raw
}
