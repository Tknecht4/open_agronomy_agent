import { Suspense, useMemo, useRef, useState } from 'react'
import { ApiError, apiPost, apiUpload } from './api'
import { WorkspaceDialog } from './WorkspaceDialog'
import { recoverableLazy as lazy } from './WorkspaceSectionBoundary'
import { importedFieldGeometry } from './FieldSetupDialog'
import { fieldArea, readableError, type Farm } from './farmTypes'
import { isBoundaryGeometry, type FieldGeometry } from './fieldGeometry'

const LeafletFieldMap = lazy(() => import('./LeafletFieldMap').then(m => ({ default: m.LeafletFieldMap })), 'Import map')
type Feature = { id: string; label: string; acres: number; geometry_type: string; properties: Record<string, unknown>; duplicate: boolean; existing_field_id?: string }
type Preview = { id: string; filename: string; features: Feature[]; warnings: string[]; coordinate_reference: unknown; feature_collection: { features: Array<{ id: string; geometry: { type: string; coordinates?: unknown } }> } }
type Receipt = { features: Array<{ feature_id: string; field_id: string; status: string }> }

const isDefiniteNonCommitRejection = (cause: unknown): boolean =>
  cause instanceof ApiError && [400, 403, 404, 413, 422].includes(cause.status)

const asObject = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}

const formatAttributeValue = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'number') return Number.isFinite(value) ? value.toLocaleString() : '—'
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(formatAttributeValue).join(', ')
  return Object.entries(asObject(value)).map(([k, v]) => `${k}: ${formatAttributeValue(v)}`).join('; ')
}

function CoordinateReferenceSummary({ value }: { value: unknown }) {
  const crs = asObject(value)
  const source = typeof crs.source_crs === 'string' ? crs.source_crs : typeof crs.crs === 'string' ? crs.crs : ''
  const target = typeof crs.target_crs === 'string' ? crs.target_crs : ''
  const reprojected = typeof crs.reprojected === 'boolean' ? crs.reprojected : null
  const entries = Object.entries(crs).filter(([, item]) => item !== null && item !== undefined && item !== '')
  if (!entries.length) return <p>Standard WGS84 latitude/longitude.</p>
  return <dl className="readable-details">
    {source ? <div><dt>Source CRS</dt><dd>{source}</dd></div> : null}
    {target ? <div><dt>Saved CRS</dt><dd>{target}</dd></div> : null}
    {reprojected !== null ? <div><dt>Reprojected</dt><dd>{reprojected ? 'Yes' : 'No'}</dd></div> : null}
    {entries.filter(([key]) => !['source_crs', 'crs', 'target_crs', 'reprojected'].includes(key)).map(([key, item]) => (
      <div key={key}><dt>{key.replace(/_/g, ' ')}</dt><dd>{formatAttributeValue(item)}</dd></div>
    ))}
  </dl>
}

export default function FieldImportDialog({ farms, initialFarm, allowNetwork, onClose, onSaved }: {
  farms: Farm[]; initialFarm: string; allowNetwork: boolean; onClose: () => void; onSaved: () => void
}) {
  const [preview, setPreview] = useState<Preview | null>(null)
  const [selected, setSelected] = useState<Record<string, boolean>>({})
  const [names, setNames] = useState<Record<string, string>>({})
  const [farmId, setFarmId] = useState(initialFarm === 'unassigned' ? '' : initialFarm)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [receipt, setReceipt] = useState<Receipt | null>(null)
  const operation = useRef(crypto.randomUUID())
  const attempted = useRef<object | null>(null)
  const hadUncertainAttempt = useRef(false)

  const parsedFeatures = useMemo(() => {
    const geometries = new Map<string, FieldGeometry>()
    const issues = new Map<string, string>()
    for (const item of preview?.feature_collection.features || []) {
      try {
        const parsed = importedFieldGeometry(item.geometry)
        if (!isBoundaryGeometry(parsed)) {
          throw new Error('A polygon boundary is required. Point-only features cannot be imported as fields.')
        }
        geometries.set(item.id, parsed)
      } catch (cause) {
        issues.set(item.id, readableError(cause))
      }
    }
    return { geometries, issues }
  }, [preview])

  const upload = async (file?: File) => {
    if (!file) return
    setBusy(true); setError('')
    try {
      const form = new FormData(); form.append('file', file)
      const value = await apiUpload<Preview>('/api/field-imports/preview', form)
      const invalidIds = new Set<string>()
      for (const item of value.feature_collection.features || []) {
        try {
          const parsed = importedFieldGeometry(item.geometry)
          if (!isBoundaryGeometry(parsed)) invalidIds.add(item.id)
        } catch {
          invalidIds.add(item.id)
        }
      }
      setPreview(value)
      setSelected(Object.fromEntries(value.features.map(item => [item.id, !item.duplicate && !invalidIds.has(item.id)])))
      setNames(Object.fromEntries(value.features.map(item => [item.id, item.label])))
      attempted.current = null; hadUncertainAttempt.current = false; operation.current = crypto.randomUUID()
    } catch (cause) { setError(readableError(cause)) } finally { setBusy(false) }
  }
  const commit = async () => {
    if (!preview) return
    setBusy(true); setError('')
    try {
      // Preserve the exact request on an uncertain transport failure; never silently create twice.
      attempted.current ||= { operation_id: operation.current, farm_id: farmId || null,
        features: preview.features.filter(item => selected[item.id] && !parsedFeatures.issues.has(item.id)).map(item => ({ feature_id: item.id, name: names[item.id].trim() })) }
      setReceipt(await apiPost<Receipt>(`/api/field-imports/${preview.id}/commit`, attempted.current))
      onSaved()
    } catch (cause) {
      // Only unlock on a first-attempt definite pre-commit rejection (never on 408/409/5xx/network uncertainty).
      if (!hadUncertainAttempt.current && isDefiniteNonCommitRejection(cause)) {
        attempted.current = null
        operation.current = crypto.randomUUID()
      } else {
        hadUncertainAttempt.current = true
      }
      setError(readableError(cause))
    } finally { setBusy(false) }
  }
  const fields = (preview?.feature_collection.features || [])
    .filter(item => selected[item.id] && parsedFeatures.geometries.has(item.id))
    .map(item => ({ id: item.id, name: names[item.id], geometry: parsedFeatures.geometries.get(item.id)! }))
  const locked = busy || Boolean(attempted.current)
  return <WorkspaceDialog title="Import fields" wide busy={busy} onClose={onClose}>
    {error ? <p role="alert" className="farm-error">{error}</p> : null}
    {receipt ? <div className="farm-form"><h3>Import saved</h3><p>{receipt.features.filter(item => item.status === 'created').length} fields created. {receipt.features.filter(item => item.status === 'duplicate_skipped').length} existing boundaries skipped.</p><p>Source attributes and complete boundaries were retained. Confirm crops in each field’s season details.</p><button type="button" className="primary-button" onClick={onClose}>View fields</button></div> : <div className="farm-form">
      <p>Review each feature, select the fields to save, and choose a farm. Holes and multipart boundaries stay intact. Source crop attributes remain unconfirmed.</p>
      <label>Boundary file <small>Accepted formats: .geojson, .zip (Shapefile), .gpkg</small><input data-dialog-initial-focus type="file" accept=".geojson,.json,.gpkg,.zip" disabled={locked} onChange={event => { void upload(event.target.files?.[0]); event.target.value = '' }} /></label>
      {busy ? <p role="status">{preview ? 'Saving reviewed fields…' : 'Reading boundaries…'}</p> : null}
      {preview ? <>
        <label>Assign to farm<select value={farmId} disabled={locked} onChange={event => setFarmId(event.target.value)}><option value="">Unassigned</option>{farms.filter(item => !item.archived).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <p>{preview.filename} · {preview.features.length} features. Identical saved boundaries are skipped on commit.</p>
        {preview.warnings.filter(warning => !warning.includes('selected by default')).map(warning => <p key={warning}>{warning}</p>)}
        <div className="farm-table-scroll"><table className="farm-field-table"><thead><tr><th>Include</th><th>Field name</th><th>Boundary</th><th>Source attributes</th></tr></thead><tbody>{preview.features.map(item => {
          const featureIssue = parsedFeatures.issues.get(item.id)
          const attributeEntries = Object.entries(item.properties || {}).filter(([, value]) => value !== null && value !== undefined && value !== '')
          return <tr key={item.id}><td><input type="checkbox" aria-label={`Import ${item.label}`} checked={Boolean(selected[item.id]) && !featureIssue} disabled={locked || item.duplicate || Boolean(featureIssue)} onChange={event => setSelected({ ...selected, [item.id]: event.target.checked })} />{item.duplicate ? <small>Duplicate</small> : featureIssue ? <small role="alert">{featureIssue}</small> : null}</td><td><input aria-label={`Name for ${item.label}`} value={names[item.id]} maxLength={160} disabled={locked || Boolean(featureIssue)} onChange={event => setNames({ ...names, [item.id]: event.target.value })} /></td><td>{item.geometry_type}<small>{fieldArea(item.acres == null ? null : item.acres * 4046.8564224)}</small></td><td>{attributeEntries.length ? <details><summary>Review attributes ({attributeEntries.length})</summary><dl className="readable-details">{attributeEntries.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{formatAttributeValue(value)}</dd></div>)}</dl></details> : <small>No source attributes</small>}</td></tr>
        })}</tbody></table></div>
        <div className="farm-map"><Suspense fallback={<p>Loading import map…</p>}><LeafletFieldMap mode="inspect" showContextLayers={false} scrollWheelZoom={false} scenarioId="boundary-import" fieldKey={preview.id} fieldLabel="Selected imports" geometry={{ kind: 'none' }} fieldCollection={fields} collectionKey={preview.id} regionalCandidates={[]} regionalFeatureCollection={null} onGeometryChange={() => {}} onStatusChange={() => {}} allowNetwork={allowNetwork} /></Suspense></div>
        <details><summary>Coordinate reference</summary><CoordinateReferenceSummary value={preview.coordinate_reference} /></details>
        <footer>
          <button type="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="button" className="primary-button" disabled={busy || !fields.length || preview.features.some(item => selected[item.id] && !parsedFeatures.issues.has(item.id) && !names[item.id]?.trim())} onClick={() => void commit()}>{attempted.current ? 'Retry the same save' : `Save ${fields.length} ${fields.length === 1 ? 'field' : 'fields'}`}</button>
        </footer>
      </> : <footer><button type="button" disabled={busy} onClick={onClose}>Cancel</button></footer>}
    </div>}
  </WorkspaceDialog>
}
