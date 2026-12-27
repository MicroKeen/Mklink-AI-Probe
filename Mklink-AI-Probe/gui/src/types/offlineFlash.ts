import type { TargetRecord } from './onlineFlash'

export interface PackageCounter {
  probe_id: string
  path: string
  state: number
  package_crc: number
  used: number
  maximum: number
  pending: number
}

export interface OfflineDiskStatus {
  counter_v1?: boolean | null
  option_register_v1?: boolean | null
  option_flash_regions_v1?: boolean | null
  option_pair_reload_v1?: boolean | null
  option_pair_rdp_v1?: boolean | null
  option_feature_page1?: number | null
  option_direct_word_v1?: boolean | null
  option_control_v1?: boolean | null
  option_power_cycle_v1?: boolean | null
  mkp_v1?: boolean | null
  hpm_v1?: boolean | null
  flash_clocks_hz?: import('../lib/flashClocks').FlashClocks
  probe_id?: string
  probes?: Array<{ probe_id: string; port: string; alias?: string; description?: string }>
  model?: 'V2' | 'V3' | 'V4' | null
  version?: string | null
  reason?: string
  available: boolean
  disk_path: string | null
  python_dir: string | null
  flm_dir: string | null
}

export interface OfflineAlgorithmCandidate {
  ram_size?: number
  processor?: string | null
  catalog_source?: string | null
  content_sha256?: string | null
  flash_size?: number
  default?: boolean
  id: string
  file_name: string
  flash_base: string
  ram_base: string
  source_kind: 'pack' | 'profile' | 'existing'
  source_token: string | null
  origin: string
  available: boolean
  on_probe: boolean
}

export interface OfflineAlgorithmConfig {
  id: string
  file_name: string
  flash_base: string
  ram_base: string
  source_kind: 'upload' | 'pack' | 'profile' | 'existing'
  source_token?: string | null
  upload_index?: number | null
  source_path?: string | null
}

export interface OfflineFirmwareConfig {
  original_name?: string
  id: string
  file_name: string
  format: 'bin' | 'hex' | 'elf' | 'axf'
  base_address: string | null
  algorithm_id: string
  algorithm_ids?: string[]
  upload_index?: number | null
  source_path?: string | null
}

export interface HpmOfflineOtp {
  words: { word: number; expected: string; desired: string }[]
  locks: number[]
  expected_hard_lock: string
  confirm_irreversible: boolean
}
export const HPM_ISP_BAUD_RATES = [115200, 1000000, 2000000, 5000000, 10000000] as const
export interface HpmIspConfig {
  baud_rate: number
  connect_timeout_ms: number
  command_timeout_ms: number
  flash_base: string
  flash_size?: string
  sector_size: number
  memory_id: string
  config_address: string
  nor_options: string[]
  rearm_mode: 'isp_reconnect'
  completion: {
    beep: boolean
    beep_duration_ms?: number
    reset: 'none' | 'software' | 'power_cycle'
    restore_voltage_mv: number | null
    power_off_ms: number
  }
}
export interface HpmIspOfflineOtp {
  target_identity: { chip_id: number; rom_version: number; soc_revision: number }
  words: { word: number; expected: number; desired: number }[]
  confirm_irreversible: true
}

export interface OfflineSerialNumber {
  address: string
  encoding: 'binary_le' | 'binary_be' | 'ascii_decimal' | 'ascii_hex'
  width: number
  start: number
  step: number
}

export interface OfflineConfigPayload {
  serial_number?: OfflineSerialNumber
  package_directory?: string
  connect_under_reset?: boolean
  confirm_restore_voltage_mv?: number
  hpm_flash_geometry?: { size: number; sector_size: number }
  expected_package_sha256?: string
  max_success_count?: number
  task_format?: 'mkp_v1' | 'hpm_v1' | 'script'
  programming_protocol?: 'debug' | 'hpm_rom_isp_uart'
  hpm_isp?: HpmIspConfig
  hpm_isp_otp?: HpmIspOfflineOtp
  beep_on_completion?: boolean
  beep_duration_ms?: number
  reset_after_download?: boolean
  verify_after_download?: boolean
  reset_mode?: 'software' | 'hardware' | 'power_cycle'
  reset_voltage_mv?: number | null
  model: 'V2' | 'V3' | 'V4'
  port?: string | null
  script_name: string
  automatic_programming?: boolean
  auto_download_count: number
  wait_idcode_timeout_ms?: number
  jtag_clock_hz?: number
  swd_clock_hz?: number
  target_part?: string | null
  board?: string | null
  hpm_flash_cfg?: [string, string, string, string] | null
  erase_all_before_download: boolean
  unlock_before_download: boolean
  lock_after_download: boolean
  security_voltage_mv: number | null
  option_bytes?: Record<string, number | string>
  hpm_user_otp?: HpmOfflineOtp
  algorithms: OfflineAlgorithmConfig[]
  firmwares: OfflineFirmwareConfig[]
}

export interface OfflineSecurityCapability {
  requires_flash_regions?: boolean
  standalone_unlock?: boolean
  required_capability?: string
  apply_method?: 'ctrl-ap' | 'register-v2' | 'register-v3' | 'direct-word' | 'option-pairs' | 'user-word'
  field_page1?: number
  model: string
  part_number: string
  supported: boolean
  unlock_supported: boolean
  lock_supported: boolean
  family: string
  reason: string
  unlock_erases_flash: boolean
  reversible_lock: boolean
  voltage_options_mv: number[]
  default_voltage_mv: number | null
}

export interface OfflinePreview {
  task_format?: 'mkp_v1' | 'hpm_v1'
  package_crc?: number
  manifest?: {
    size: number; sha256: string; record_count: number; program_bytes: number; erase_bytes: number; verify: boolean
    algorithms: Array<{ sha256: string; has_verify: boolean }>
    records: Array<{ kind: string; address: number; length: number; sha256?: string; action?: number }>
  }
  required_capabilities?: string[]
  model: 'V2' | 'V3' | 'V4'
  script_name: string
  script: string
}

export interface OfflineDeployResult {
  recovered_previous?: boolean
  used?: number
  max_success_count?: number
  package_crc?: number
  task_format?: 'mkp_v1' | 'hpm_v1'
  acquisition?: { errors: string[] }
  status: 'deployed'
  model: 'V2' | 'V3' | 'V4'
  script_name: string
  files: string[]
  file_count?: number
  truncated?: boolean
}

export interface OfflineTriggerResult {
  receipt?: { detail: number }
  acquisition?: { errors: string[] }
  status: 'completed' | 'failed' | 'unknown'
  lines: string[]
}

export interface OfflineTargetState {
  query: string
  results: TargetRecord[]
  busy: boolean
  error: string
}
