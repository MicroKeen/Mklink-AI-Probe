import type { StreamWorker } from './streamClient'
import type { DecoderPortCommand } from '../../workers/streamDecoder.worker'

// A six-plot grid and its variable card share a thread. Larger layouts use
// additional threads to bound blocking. Each client owns its socket and history.
const clientsPerWorker = 7

export function createPlotWorkerPool(makeWorker = () => new Worker(
  new URL('../../workers/streamDecoder.worker.ts', import.meta.url), { type: 'module' },
)) {
  const groups = new Map<Worker, Set<StreamWorker>>()
  let nextId = 0

  function newGroup(): [Worker, Set<StreamWorker>] {
    const worker = makeWorker()
    const plots = new Set<StreamWorker>()
    groups.set(worker, plots)
    worker.onerror = event => {
      groups.delete(worker)
      const affected = [...plots]
      for (const plot of affected) plot.terminate()
      for (const plot of affected) plot.onerror?.(event)
    }
    return [worker, plots]
  }

  return (): StreamWorker => {
    const [worker, plots] = [...groups].find(([, group]) => group.size < clientsPerWorker) ?? newGroup()
    const id = ++nextId
    const { port1, port2 } = new MessageChannel()
    let opened = false
    const plot: StreamWorker = {
      onmessage: null,
      onerror: null,
      postMessage(message, transfer = []) {
        if (plots.has(plot)) port1.postMessage(message, transfer)
      },
      terminate() {
        if (!plots.delete(plot)) return
        port1.onmessage = null
        port1.close()
        if (!plots.size) {
          groups.delete(worker)
          worker.onerror = null
          worker.terminate()
        } else if (opened && groups.has(worker)) {
          worker.postMessage({ type: 'close-decoder', id } satisfies DecoderPortCommand)
        }
      },
    }
    plots.add(plot)
    port1.onmessage = event => {
      if (event.data.type === 'decoder-failed') {
        plot.terminate()
        plot.onerror?.(new ErrorEvent('error', { message: event.data.message }))
      } else {
        plot.onmessage?.(event)
      }
    }
    try {
      worker.postMessage({ type: 'open-decoder', id, port: port2 } satisfies DecoderPortCommand, [port2])
      opened = true
      return plot
    } catch (error) {
      port2.close()
      plot.terminate()
      throw error
    }
  }
}
