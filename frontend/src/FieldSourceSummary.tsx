import type { SourceState } from './farmTypes'
import { displayDate, imagerySourceLabel } from './fieldLabels'
import { safeSourceUrl } from './mapPresentation'
import { cropCoverFacts } from './sourceCards'

export const sourceStateLabel = (state: string) => ({ not_requested: 'Not checked', queued: 'Waiting', running: 'Updating', available: 'Available', partial: 'Partial coverage', no_match: 'No match', not_applicable: 'Not applicable', jurisdiction_unknown: 'Location unavailable', not_installed: 'Source needs setup', integrity_failed: 'Source could not be verified', credentials_required: 'Source sign-in required', offline: 'Offline', provider_error: 'Source unavailable', rate_limited: 'Source request limit', invalid_geometry: 'Location or geometry needs review', unsupported_geometry: 'Geometry not supported by this source', superseded: 'Previous boundary', failed: 'Update failed', cancelled: 'Cancelled', interrupted: 'Interrupted', completed: 'Updated' }[state] || state.replace(/_/g, ' '))
const object = (value: unknown): Record<string, unknown> => value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
const text = (value: unknown) => typeof value === 'string' ? value : ''
const number = (value: unknown, unit: string) => typeof value === 'number' && Number.isFinite(value) ? `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })}${unit}` : 'Unknown'

function SourceValues({ source, values }: { source: string; values: unknown }) {
  const raw = object(values)
  if (source === 'weather') {
    const parameters = object(raw.parameter_summary)
    return <><p>{displayDate(text(raw.observation_start))} – {displayDate(text(raw.observation_end))}</p><dl>
      <div><dt>Mean temperature</dt><dd>{number(object(parameters.T2M).mean, ' °C')}</dd></div>
      <div><dt>Rain + snow water equivalent</dt><dd>{number(object(parameters.PRECTOTCORR).sum, ' mm')}</dd></div>
      <div><dt>Days reported</dt><dd>{number(raw.observed_day_count, '')} of {number(raw.requested_day_count, '')}</dd></div>
    </dl></>
  }
  if (source === 'soil') {
    const landscapes = Array.isArray(raw.landscapes) ? raw.landscapes.map(object) : []
    const mapUnits = Array.isArray(raw.map_units) ? raw.map_units.map(object) : []
    return <>{landscapes.slice(0, 3).map((row, index) => <p key={index}>{text(row.soil_great_group) || text(row.soil_order) || 'Unnamed soil landscape'}</p>)}
      {mapUnits.slice(0, 3).map((row, index) => <p key={index}>{text(row.muname) || text(row.name) || 'Mapped soil unit'}</p>)}</>
  }
  if (source === 'crop_cover') {
    if (raw.status === 'not_applicable') return null
    const facts = cropCoverFacts(raw)
    return facts.length ? <>{facts.map(fact => <p key={fact}>{fact}</p>)}</> : <p>Previous point-sample result. Refresh to check mapped coverage.</p>
  }
  if (source === 'imagery') {
    const scenes = Array.isArray(raw.scenes) ? raw.scenes.map(object) : []
    const latest = scenes.map(row => text(row.acquired_at)).filter(Boolean).sort().pop()
    return <p>{scenes.length} images found in the last search{latest ? ` · latest ${displayDate(latest)}` : ''}</p>
  }
  return null
}

export function FieldSourceSummary({ source, result }: { source: string; result: SourceState }) {
  const successful = ['available', 'partial', 'no_match', 'not_applicable'].includes(result.availability)
  const retained = successful ? result : result.last_success
  const raw = object(retained?.values)
  const provider = object(raw.provider)
  const sourceUrl = text(raw.source) || text(provider.catalog_url)
  const name = text(raw.source_name) || (source === 'weather' ? 'NASA POWER' : source === 'imagery' ? imagerySourceLabel(text(provider.id), text(provider.name)) : text(raw.provider))
  return <section className="field-source-summary">
    <div className="field-source-heading"><h4>{source === 'crop_cover' ? 'Historical crop cover' : source.charAt(0).toUpperCase() + source.slice(1)}</h4>
    <p className="field-source-state"><strong>{sourceStateLabel(result.availability)}</strong>{result.refresh_status ? <span>{sourceStateLabel(result.refresh_status)}</span> : null}{result.freshness === 'stale' ? <span>Out of date</span> : null}</p></div>
    {retained?.values ? <>{!successful ? <p>Previous successful check · {retained.freshness === 'stale' ? 'out of date' : 'retained'}</p> : null}<SourceValues source={source} values={retained.values} /></> : null}
    {result.fetched_at ? <small className="field-source-checked">Checked {displayDate(result.fetched_at, true)}</small> : null}
    {result.message && (!successful || result.availability === 'not_applicable') ? <p>{result.message}</p> : null}
    {(name || text(raw.coverage) || safeSourceUrl(sourceUrl) || result.observed_at) ? <details><summary>Source details</summary>{name ? <p><strong>{name}</strong></p> : null}{text(raw.coverage) ? <p>{text(raw.coverage)}</p> : null}{safeSourceUrl(sourceUrl) ? <a href={sourceUrl} target="_blank" rel="noreferrer">Open source</a> : null}{result.observed_at ? <p>Observation: {String(result.observed_at).length === 4 ? result.observed_at : displayDate(String(result.observed_at))}</p> : null}</details> : null}
  </section>
}
