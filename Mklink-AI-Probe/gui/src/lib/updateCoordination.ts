import { ref, type InjectionKey, type Ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import type { FirmwareUpdateNotice } from '../types/mklink'

export function hasNewerProbeFirmware(notice?: FirmwareUpdateNotice | null): boolean {
  if (notice?.status !== 'available') return false
  const version = /^V(\d+)\.(\d+)\.(\d+)$/i
  const installed = version.exec(notice.current_version ?? '')
  const published = version.exec(notice.latest_version ?? '')
  if (!installed || !published || installed[1] !== published[1]) return false
  const minor = Number(published[2]) - Number(installed[2])
  return minor > 0 || (minor === 0 && Number(published[3]) > Number(installed[3]))
}

export interface UpdateCoordination {
  clientPending: Ref<boolean>
  clientInstalling: Ref<boolean>
  firmwareBusy: Ref<boolean>
}
export const updateCoordinationKey: InjectionKey<UpdateCoordination> = Symbol('updateCoordination')
export function idleUpdateCoordination(): UpdateCoordination {
  return { clientPending: ref(false), clientInstalling: ref(false), firmwareBusy: ref(false) }
}

export async function prepareDesktopOverwrite(): Promise<void> {
  await invoke('prepare_desktop_overwrite')
}

export async function reserveHostUpdate(): Promise<(() => Promise<void>) | undefined> {
  const acquired = await invoke<boolean>('begin_desktop_install')
  if (acquired) return () => invoke<void>('end_desktop_install')
}
