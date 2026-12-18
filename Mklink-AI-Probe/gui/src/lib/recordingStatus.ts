import { ref, shallowRef, type InjectionKey } from 'vue'

export type Recording = {
  active: boolean
  state: string
  samples?: number
  path?: string
  error?: string
  export_state?: string
  export_path?: string
  export_error?: string
  export_parts?: number
}

export const superWatchRecordingEndpoint = '/api/dash/superwatch/recording'
type RecordingRequest = () => Promise<Recording>
export const superWatchRecordingKey: InjectionKey<ReturnType<typeof createRecordingStatus>> = Symbol('superwatch-recording')

// One coordinator per dashboard. Never retain a picker, operation context or
// workspace callback from a panel that has left the dashboard.
export function createRecordingStatus() {
  const readers = new Set<RecordingRequest>()
  const status = shallowRef<Recording>({ active: false, state: 'idle' })
  const pollingError = ref('')
  const busy = ref(false)
  const session = ref(0)
  let generation = 0
  let timer: ReturnType<typeof setTimeout> | undefined

  function schedule(ticket: number) {
    if (ticket === generation && readers.size) timer = setTimeout(poll, 1000)
  }

  async function poll() {
    const read = readers.values().next().value
    if (!read) return
    const ticket = generation
    try {
      const result = await read()
      if (ticket === generation) {
        pollingError.value = ''
        status.value = result
      }
    } catch (cause) {
      if (ticket === generation) pollingError.value = String(cause)
    } finally { schedule(ticket) }
  }

  function reset() {
    session.value++
    generation++
    clearTimeout(timer)
    busy.value = false
    pollingError.value = ''
    status.value = { active: false, state: 'idle' }
    if (readers.size) void poll()
  }

  function subscribe(read: RecordingRequest) {
    readers.add(read)
    if (readers.size === 1) void poll()
    return () => {
      readers.delete(read)
      if (!readers.size) reset()
    }
  }

  // A slow status GET must not undo a newer start/stop/export result. Only
  // explicit actions use their initiating panel's guarded request and inputs.
  async function perform(request: RecordingRequest) {
    if (busy.value) throw new Error('Recording controls are busy')
    const ticket = ++generation
    clearTimeout(timer)
    busy.value = true
    try {
      const result = await request()
      if (ticket !== generation) {
        throw Object.assign(new Error('Recording session changed. Check the original recording status.'), { unknown: true })
      }
      pollingError.value = ''
      status.value = result
    } finally {
      if (ticket === generation) {
        busy.value = false
        schedule(ticket)
      }
    }
  }

  return { status, pollingError, busy, session, subscribe, perform, reset }
}
