type PowerMetric = { days?: number; mean?: number; sum?: number }
export type PowerCoverageInput = {
  status?: string
  requested_day_count?: number
  observed_day_count?: number
  observation_start?: string | null
  observation_end?: string | null
  parameter_summary?: Record<string, PowerMetric>
}
const parameters = ['T2M', 'PRECTOTCORR', 'WS2M'] as const
const validNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const usable = (metric?: PowerMetric) => !!metric && validNumber(metric.days) && metric.days > 0 && (validNumber(metric.mean) || validNumber(metric.sum))

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const

const parseUtcDate = (raw?: string | null): { year: number; month: number; day: number } | null => {
  if (!raw) return null
  const trimmed = raw.trim()
  const match = /^(\d{4})-?(\d{2})-?(\d{2})$/.exec(trimmed)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  if (month < 1 || month > 12 || day < 1 || day > 31) return null
  return { year, month, day }
}

export function formatUtcDateRange(start?: string | null, end?: string | null): string {
  const first = parseUtcDate(start)
  const last = parseUtcDate(end)
  if (!first && !last) return ''
  if (first && (!last || (first.year === last.year && first.month === last.month && first.day === last.day))) {
    return `${MONTHS[first.month - 1]} ${first.day}, ${first.year}`
  }
  if (!first && last) {
    return `${MONTHS[last.month - 1]} ${last.day}, ${last.year}`
  }
  if (!first || !last) return ''
  if (first.year === last.year && first.month === last.month) {
    return `${MONTHS[first.month - 1]} ${first.day}–${last.day}, ${first.year}`
  }
  if (first.year === last.year) {
    return `${MONTHS[first.month - 1]} ${first.day} – ${MONTHS[last.month - 1]} ${last.day}, ${first.year}`
  }
  return `${MONTHS[first.month - 1]} ${first.day}, ${first.year} – ${MONTHS[last.month - 1]} ${last.day}, ${last.year}`
}

export function powerCoverage(payload?: PowerCoverageInput) {
  const requested = payload?.requested_day_count && payload.requested_day_count > 0 ? payload.requested_day_count : 3
  const metrics = parameters.map(key => payload?.parameter_summary?.[key])
  const observed = payload?.observed_day_count ?? Math.max(0, ...metrics.filter(usable).map(metric => metric?.days || 0))
  const permittedStatus = !payload?.status || ['available', 'partial_available'].includes(payload.status)
  const hasData = permittedStatus && observed > 0 && metrics.some(usable)
  const complete = hasData && payload?.status !== 'partial_available' && metrics.every(metric => usable(metric) && (metric?.days || 0) >= requested)
  const status = hasData ? complete ? 'available' : 'partial_available' : 'unavailable'
  const first = payload?.observation_start
  const last = payload?.observation_end
  const range = formatUtcDateRange(first, last)
  return {
    status,
    hasData,
    observed,
    requested,
    label: hasData ? `${observed} of ${requested} requested days available` : 'No usable observations in this window',
    observationLabel: range ? `Observed ${range}` : 'Observation dates not reported',
  } as const
}
