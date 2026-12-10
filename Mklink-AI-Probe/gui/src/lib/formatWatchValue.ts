export function formatWatchValue(value: number | boolean | undefined): string {
  if (typeof value !== 'number') return value === undefined ? '—' : String(value)
  if (!Number.isFinite(value)) return '—'
  return Number.isInteger(value) ? String(value) : value.toPrecision(7)
}
