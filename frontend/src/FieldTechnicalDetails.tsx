import type { FieldSummary } from './farmTypes'
import { displayDate, readableLabel } from './fieldLabels'

type UnknownRecord = Record<string, unknown>

const asRecord = (value: unknown): UnknownRecord | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as UnknownRecord : null

const asText = (value: unknown): string =>
  typeof value === 'string' && value.trim() ? value.trim() : ''

export function FieldBoundaryTechnicalDetails({ field }: { field: FieldSummary }) {
  const mapped = field.mapped_location
  const boundaryImport = asRecord(field.boundary_import)
  const importReceipt = asRecord(boundaryImport?.import_receipt)
  const crs = asRecord(boundaryImport?.coordinate_reference)
  const selectedFeature = asRecord(boundaryImport?.selected_feature)
  const confirmation = asRecord(field.location_confirmation)
  const revisions = Array.isArray(field.geometry_revisions) ? field.geometry_revisions : []

  return (
    <div className="field-technical-details">
      <dl className="field-technical-list">
        <div>
          <dt>Mapped location</dt>
          <dd>
            {mapped ? (
              <>
                <strong>{mapped.label || [mapped.county_rm, mapped.province_state, mapped.country].filter(Boolean).join(', ') || 'Location recorded'}</strong>
                {mapped.status ? <span> · {readableLabel(mapped.status)}</span> : null}
                {mapped.message ? <small>{mapped.message}</small> : null}
              </>
            ) : 'Not resolved yet'}
          </dd>
        </div>

        {confirmation ? (
          <div>
            <dt>Location confirmation</dt>
            <dd>
              {readableLabel(asText(confirmation.status) || 'recorded')}
              {asText(confirmation.confirmed_at) ? ` · ${displayDate(asText(confirmation.confirmed_at))}` : ''}
              {asText(confirmation.note) ? <small>{asText(confirmation.note)}</small> : null}
            </dd>
          </div>
        ) : null}

        {boundaryImport ? (
          <div>
            <dt>Boundary import</dt>
            <dd>
              <strong>{asText(importReceipt?.filename) || asText(boundaryImport.filename) || 'Imported boundary'}</strong>
              {asText(selectedFeature?.label) ? ` · ${asText(selectedFeature?.label)}` : ''}
              {asText(crs?.source_crs) ? ` · CRS ${asText(crs?.source_crs)}` : ''}
              {asText(boundaryImport.validity) ? ` · ${readableLabel(asText(boundaryImport.validity))}` : ''}
            </dd>
          </div>
        ) : null}

        <div>
          <dt>Geometry revisions</dt>
          <dd>
            {revisions.length ? (
              <ul className="field-revision-list">
                {revisions.slice(0, 5).map((rev, index) => (
                  <li key={rev.id}>
                    <span>{index === 0 ? 'Current' : 'Earlier'}</span>
                    <span>{displayDate(rev.created_at, true)}</span>
                    <code>{rev.geometry_sha256.slice(0, 12)}</code>
                  </li>
                ))}
                {revisions.length > 5 ? <li>+{revisions.length - 5} earlier revision{revisions.length - 5 === 1 ? '' : 's'}</li> : null}
              </ul>
            ) : 'No saved boundary revisions'}
          </dd>
        </div>
      </dl>
    </div>
  )
}

export function FieldRegionalRecord({ publicContext }: { publicContext: FieldSummary['public_context'] }) {
  const regional = asRecord(publicContext?.regional)
  const lineage = asRecord(publicContext?.lineage)
  const intersections = Array.isArray(regional?.regional_intersections)
    ? regional.regional_intersections.map(asRecord).filter((item): item is UnknownRecord => Boolean(item))
    : []
  const candidates = Array.isArray(regional?.candidate_regions)
    ? regional.candidate_regions.map(asRecord).filter((item): item is UnknownRecord => Boolean(item))
    : []
  const layerStatuses = Array.isArray(regional?.official_layer_status)
    ? regional.official_layer_status.map(asRecord).filter((item): item is UnknownRecord => Boolean(item))
    : []
  const disclaimer = asText(regional?.disclaimer)

  return (
    <div className="field-technical-details">
      <dl className="field-technical-list">
        <div>
          <dt>Evidence role</dt>
          <dd>{readableLabel(publicContext?.role || 'regional_prior')} · {readableLabel(publicContext?.freshness || 'unknown')}</dd>
        </div>
        {lineage && asText(lineage.fetched_at) ? (
          <div>
            <dt>Last checked</dt>
            <dd>{displayDate(asText(lineage.fetched_at), true)}</dd>
          </div>
        ) : null}
      </dl>

      {intersections.length ? (
        <ul className="field-regional-matches">
          {intersections.slice(0, 6).map((item, idx) => (
            <li key={`${asText(item.layer_id)}-${asText(item.code)}-${idx}`}>
              <strong>{asText(item.name) || asText(item.code) || 'Regional match'}</strong>
              <span>{[asText(item.system), asText(item.code), asText(item.source_scale_label) || asText(item.source_scale_range)].filter(Boolean).join(' · ')}</span>
              {asText(item.soil_summary) ? <small>{asText(item.soil_summary)}</small> : null}
              {asText(item.drainage_class) || asText(item.capability_class) ? (
                <small>{[asText(item.drainage_class) ? `Drainage: ${asText(item.drainage_class)}` : '', asText(item.capability_class) ? `Capability: ${asText(item.capability_class)}` : ''].filter(Boolean).join(' · ')}</small>
              ) : null}
            </li>
          ))}
        </ul>
      ) : candidates.length ? (
        <ul className="field-regional-matches">
          {candidates.slice(0, 6).map((item, idx) => (
            <li key={`${asText(item.system)}-${asText(item.code)}-${idx}`}>
              <strong>{asText(item.name) || asText(item.code)}</strong>
              <span>{[asText(item.system), asText(item.code)].filter(Boolean).join(' · ')}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="field-technical-empty">No saved regional layer matches yet.</p>
      )}

      {layerStatuses.length ? (
        <div className="layer-status-list">
          {layerStatuses.map((layer, idx) => (
            <span key={`${asText(layer.layer_id)}-${idx}`} className={`layer-status ${asText(layer.status) || 'unknown'}`}>
              {asText(layer.system) || asText(layer.layer_id)}: {asText(layer.status) === 'matched' ? `${Number(layer.match_count || 0)} match${Number(layer.match_count || 0) === 1 ? '' : 'es'}` : asText(layer.message) || readableLabel(asText(layer.status))}
            </span>
          ))}
        </div>
      ) : null}

      {disclaimer ? <small className="field-technical-note">{disclaimer}</small> : null}
    </div>
  )
}
