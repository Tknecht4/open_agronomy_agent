import { GeometryCoordinateEditor } from './GeometryCoordinateEditor'
import { boundaryImportFromUpload, type BoundaryImportSnapshot } from './boundaryImport'
import { Suspense, useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Pencil, Upload, Check, SlidersHorizontal, Undo2, Redo2 } from 'lucide-react'
import { WorkspaceDialog } from './WorkspaceDialog'
import { recoverableLazy as lazy } from './WorkspaceSectionBoundary'
import {
  completeBoundaryGeometry,
  createGeometryHistory,
  currentGeometryHistory,
  estimatePolygonAcres,
  fieldBoundaryIssue,
  fieldGeometryIssue,
  geometryAreaM2,
  hasEditableBoundary,
  isBoundaryGeometry,
  pushGeometryHistory,
  redoGeometryHistory,
  undoGeometryHistory,
  validFieldPoint,
  type CompleteBoundary,
  type FieldGeometry,
  type GeometryHistory,
  type MapMode,
} from './fieldGeometry'
import { ApiError, apiUpload } from './api'
import type { Farm } from './farmTypes'
import './FarmWorkspace.css'

const LeafletFieldMap = lazy(() => import('./LeafletFieldMap').then(module => ({ default: module.LeafletFieldMap })), 'Field map')
export type NewFieldDraft = {
  operationId: string; season: number; name: string; crop: string; jurisdiction: string; region: string; concern: string;
  geometry: FieldGeometry; acres: string; notes: string; farmId?: string | null; boundaryImport?: BoundaryImportSnapshot;
}
type UploadFeature = { id: string; label: string; acres: number; geometry_type?: string; properties?: Record<string, unknown> }
type UploadGeometry = { type: string; coordinates?: unknown; geometry?: { type: string; coordinates?: unknown } }
type UploadGeoFeature = { type: 'Feature'; id?: string; geometry: UploadGeometry; properties?: Record<string, unknown> }
type BoundaryResponse = {
  import_receipt?: BoundaryImportSnapshot['import_receipt']; coordinate_reference?: Record<string, unknown>;
  geometry: UploadGeometry;
  filename: string; feature_count?: number; warnings?: string[]; selected_feature_id?: string;
  feature_summaries?: UploadFeature[];
  feature_collection?: { type: 'FeatureCollection'; features: UploadGeoFeature[] };
}

export const importedFieldGeometry = (value: BoundaryResponse['geometry']): FieldGeometry => {
  const geometry = value.type === 'Feature' && value.geometry ? value.geometry : value
  if (geometry.type === 'Point' && Array.isArray(geometry.coordinates)) {
    const [lon, lat] = geometry.coordinates
    if (typeof lat === 'number' && typeof lon === 'number' && validFieldPoint({ lat, lon })) return { kind: 'point', point: { lat, lon } }
  }
  if ((geometry.type === 'MultiPolygon' || geometry.type === 'Polygon' && Array.isArray(geometry.coordinates) && geometry.coordinates.length > 1) && Array.isArray(geometry.coordinates)) {
    return completeBoundaryGeometry(geometry as CompleteBoundary)
  }
  if (geometry.type === 'Polygon' && Array.isArray(geometry.coordinates)) {
    // A field ring with holes cannot be represented by the current editable map contract.
    if (geometry.coordinates.length !== 1) throw new Error('This boundary contains holes. Import a single exterior field boundary.')
    const ring = geometry.coordinates[0] as unknown[]
    if (!Array.isArray(ring)) throw new Error('Invalid polygon coordinates.')
    const points = ring.map(value => {
      if (!Array.isArray(value) || typeof value[0] !== 'number' || typeof value[1] !== 'number') throw new Error('Invalid boundary coordinates.')
      return { lat: value[1], lon: value[0] }
    })
    if (points.length > 1 && points[0].lat === points[points.length - 1]?.lat && points[0].lon === points[points.length - 1]?.lon) points.pop()
    const result: FieldGeometry = { kind: 'polygon', points, acres: estimatePolygonAcres(points) }
    const issue = fieldGeometryIssue(result)
    if (issue) throw new Error(issue)
    return result
  }
  throw new Error('Choose a single point or polygon. Multipart boundaries must be separated before editing.')
}

const isDefiniteNonCommitRejection = (cause: unknown): boolean =>
  cause instanceof ApiError && [400, 403, 404, 413, 422].includes(cause.status)

export function FieldSetupDialog({ onClose, onSave, allowNetwork, farms, initialFarmId }: {
  onClose: () => void; onSave: (draft: NewFieldDraft) => Promise<void>; allowNetwork: boolean;
  previousRegion?: { region: string; jurisdiction: string };
  farms?: Farm[];
  initialFarmId?: string | null;
}) {
  const operationId = useRef(crypto.randomUUID())
  const lastRejectedKeyRef = useRef<string | null>(null)
  const hadUncertainAttemptRef = useRef(false)
  const activeFarms = (farms || []).filter(item => !item.archived)
  const [step, setStep] = useState(0)
  const [name, setName] = useState('')
  const [crop, setCrop] = useState('')
  const [farmId, setFarmId] = useState(() => {
    if (farms) return initialFarmId && activeFarms.some(item => item.id === initialFarmId) ? initialFarmId : ''
    return initialFarmId || ''
  })
  const [season, setSeason] = useState(() => { const year = Number(new URLSearchParams(window.location.hash.split('?')[1] || '').get('season')); return year >= 1900 && year <= 2200 ? year : new Date().getFullYear() })
  const [history, setHistory] = useState<GeometryHistory>(() => createGeometryHistory({ kind: 'none' }))
  const [mode, setMode] = useState<MapMode>('boundary')
  const [status, setStatus] = useState('Click around the field edge on the map, then click the first corner or Finish after three corners. Or import a boundary.')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [upload, setUpload] = useState<BoundaryResponse | null>(null)
  const [uploadNote, setUploadNote] = useState('')
  const [selectedFeature, setSelectedFeature] = useState('')
  const [confirmDiscard, setConfirmDiscard] = useState(false)
  const mountedRef = useRef(true)
  const requestIdRef = useRef(0)
  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false; requestIdRef.current += 1 }
  }, [])
  const geometry = currentGeometryHistory(history)
  const canUndo = history.index > 0
  const canRedo = history.index < history.entries.length - 1
  const issue = fieldBoundaryIssue(geometry)
  const hasPolygon = hasEditableBoundary(geometry)
  const dirty = Boolean(name || crop || uploadNote || geometry.kind !== 'none')
  const requestClose = () => {
    if (busy) return
    if (dirty) setConfirmDiscard(true)
    else onClose()
  }
  const setManualGeometry = (next: FieldGeometry) => {
    if (busy) return
    requestIdRef.current += 1
    setError('')
    setHistory(current => pushGeometryHistory(current, next))
    setUpload(null); setUploadNote(''); setSelectedFeature('')
  }
  const syncModeAfterHistoryMove = (previous: FieldGeometry, restored: FieldGeometry) => {
    if (!hasEditableBoundary(restored)) {
      if (mode !== 'boundary') setMode('boundary')
    } else if (mode !== 'edit' && (previous.kind === 'none' || mode === 'inspect')) {
      setMode('edit')
    }
  }
  const undoGeometry = () => {
    if (busy || !canUndo) return
    const previous = currentGeometryHistory(history)
    const nextHistory = undoGeometryHistory(history)
    const restored = currentGeometryHistory(nextHistory)
    setHistory(nextHistory)
    syncModeAfterHistoryMove(previous, restored)
    setStatus('Undid boundary change.')
  }
  const redoGeometry = () => {
    if (busy || !canRedo) return
    const previous = currentGeometryHistory(history)
    const nextHistory = redoGeometryHistory(history)
    const restored = currentGeometryHistory(nextHistory)
    setHistory(nextHistory)
    syncModeAfterHistoryMove(previous, restored)
    setStatus('Redid boundary change.')
  }
  const chooseFeature = (payload: BoundaryResponse, id: string) => {
    const features = payload.feature_collection?.features
    const selected = features?.find(feature => String(feature.id ?? '') === id)
      || (features?.length === 1 && !id ? features[0] : undefined)
    if (features?.length && !selected) throw new Error('The selected field was not found in this upload. Choose another field or import again.')
    if (!features?.length && (payload.feature_count || payload.feature_summaries?.length || 0) > 1) {
      throw new Error('This file contains multiple fields, but their boundaries are unavailable. Import one field at a time.')
    }
    const next = importedFieldGeometry(selected?.geometry || payload.geometry)
    if (!isBoundaryGeometry(next)) {
      throw new Error('Field boundaries must be a polygon. Upload a polygon boundary or draw one on the map.')
    }
    setHistory(current => pushGeometryHistory(current, next))
    setMode('edit')
    setSelectedFeature(id)
    const label = payload.feature_summaries?.find(feature => feature.id === id)?.label
    if (!name && label) setName(label)
    setUploadNote(`Imported from ${payload.filename}${label ? ` · ${label}` : ''}. Check the boundary before saving.`)
    setStatus('Imported boundary ready. Drag corners to refine or continue.')
  }
  const importFile = async (file?: File) => {
    if (!file) return
    const requestId = ++requestIdRef.current
    setBusy(true); setError('')
    try {
      const form = new FormData(); form.append('file', file)
      const payload = await apiUpload<BoundaryResponse>('/api/geo/boundary-upload?intersect=false', form)
      if (!mountedRef.current || requestId !== requestIdRef.current) return
      chooseFeature(payload, payload.selected_feature_id || payload.feature_summaries?.[0]?.id || '')
      setUpload(payload)
    } catch (cause) { if (mountedRef.current && requestId === requestIdRef.current) setError(String((cause as Error)?.message || cause)) }
    finally { if (mountedRef.current && requestId === requestIdRef.current) setBusy(false) }
  }
  const save = async () => {
    if (busy || !hasPolygon || issue !== null) return
    setBusy(true); setError('')
    const draftPayload = {
      season,
      name: name.trim(),
      crop: crop.trim(),
      region: '',
      jurisdiction: '',
      geometry,
      acres: String(Math.round(geometry.acres)),
      concern: '',
      notes: uploadNote,
      ...(farms ? { farmId: farmId || null } : {}),
      boundaryImport: boundaryImportFromUpload(upload, upload?.feature_summaries?.find(feature => feature.id === selectedFeature) || null),
    }
    const payloadKey = JSON.stringify(draftPayload)
    // Rotate operationId only after a first-attempt definite pre-commit rejection (never after 408/409/5xx/network uncertainty).
    if (!hadUncertainAttemptRef.current && lastRejectedKeyRef.current !== null && lastRejectedKeyRef.current !== payloadKey) {
      operationId.current = crypto.randomUUID()
      lastRejectedKeyRef.current = null
    }
    try {
      await onSave({ operationId: operationId.current, ...draftPayload })
      lastRejectedKeyRef.current = null
      hadUncertainAttemptRef.current = false
    } catch (cause) {
      if (!hadUncertainAttemptRef.current && isDefiniteNonCommitRejection(cause)) {
        lastRejectedKeyRef.current = payloadKey
      } else {
        hadUncertainAttemptRef.current = true
        lastRejectedKeyRef.current = null
      }
      if (mountedRef.current) setError(String((cause as Error)?.message || cause))
    } finally {
      if (mountedRef.current) setBusy(false)
    }
  }
  const advanceStep = () => {
    if (step === 1 && mode === 'boundary' && hasPolygon && issue === null) {
      setMode('edit')
    }
    setStep(step + 1)
  }
  return <WorkspaceDialog title="Add a field" className="field-setup-dialog" onClose={requestClose} busy={busy} wide>
    <ol className="setup-steps" aria-label="Field setup progress">
      {['Name & crop', 'Boundary', 'Review'].map((label, index) => <li key={label} aria-current={step === index ? 'step' : undefined} className={step === index ? 'active' : step > index ? 'complete' : ''}>
        <span>{step > index ? <Check size={14} /> : index + 1}</span>{label}
      </li>)}</ol>
    <div className="setup-body">
      {error ? <p role="alert" className="inline-error">{error}</p> : null}
      {confirmDiscard ? <div className="setup-discard-confirm" role="alertdialog" aria-label="Discard field draft?">
        <p>Discard this field draft? Your entries and unsaved boundary will be lost.</p>
        <div className="setup-discard-actions">
          <button type="button" autoFocus onClick={() => setConfirmDiscard(false)}>Keep editing</button>
          <button type="button" onClick={onClose}>Discard draft</button>
        </div>
      </div> : null}
      {step === 0 ? <div className="setup-details">
        <div><span className="eyebrow">New field</span><h3>Field details</h3><p>Start with a name and crop, then draw or import the field boundary.</p></div>
        <label>Field name<input data-dialog-initial-focus value={name} onChange={event => setName(event.target.value)} placeholder="e.g. North quarter" maxLength={160} /></label>
        {activeFarms.length ? <label>Farm <span className="optional">optional</span><select aria-label="Assign to farm" value={farmId} onChange={event => setFarmId(event.target.value)}><option value="">Unassigned</option>{activeFarms.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label> : null}
        <label>Crop for {season} <span className="optional">optional</span><input value={crop} list="field-crops" onChange={event => setCrop(event.target.value)} placeholder="Choose or type a crop" /></label>
        <label>Season year<input type="number" min="1900" max="2200" value={season} onChange={event => { const year = Number(event.target.value); if (year >= 1900 && year <= 2200) setSeason(year) }} /></label>
        <datalist id="field-crops">{['Barley', 'Canola', 'Wheat', 'Oats', 'Corn', 'Soybean', 'Lentils', 'Peas', 'Forage'].map(value => <option key={value} value={value} />)}</datalist>
      </div> : null}
      {step === 1 ? <div className="setup-location">
        <div className="setup-location-heading"><div><h3>Draw or import the field boundary</h3><p>Fields require a polygon boundary. Click corners on the map or import a GeoJSON, Shapefile (.zip), or GeoPackage file.</p></div></div>
        <div className="location-methods" role="group" aria-label="Boundary method">
          <button type="button" disabled={busy} aria-pressed={mode === 'boundary'} onClick={() => {
            if (mode !== 'boundary' || geometry.kind !== 'polygon') setManualGeometry({ kind: 'none' })
            setMode('boundary')
            setStatus('Click around the field edge, then click the first corner or Finish after three corners.')
          }}><Pencil size={16} /> Draw boundary</button>
          <button type="button" disabled={busy || !hasPolygon} aria-pressed={mode === 'edit'} onClick={() => {
            setMode('edit')
            setStatus('Drag corners to reshape, drag midpoints or click an edge to add a corner, or right-click / Shift-click a corner to remove it.')
          }}><SlidersHorizontal size={16} /> Edit boundary</button>
          <label className="upload-button"><Upload size={16} /> Import boundary<input type="file" aria-label="Import field boundary" accept=".geojson,.json,.zip,.gpkg" disabled={busy} onChange={event => { void importFile(event.target.files?.[0]); event.target.value = '' }} /></label>
          <button type="button" disabled={busy || !canUndo} onClick={undoGeometry}><Undo2 size={16} /> Undo</button>
          <button type="button" disabled={busy || !canRedo} onClick={redoGeometry}><Redo2 size={16} /> Redo</button>
        </div>
        <div className="setup-map"><Suspense fallback={<p>Loading map…</p>}><LeafletFieldMap fieldKey="new-field-wizard" viewportKey="new-field-wizard" showContextLayers={false} scrollWheelZoom={false} mode={busy ? 'inspect' : mode} scenarioId="new-field" fieldLabel={name || 'New field'} geometry={geometry}
          regionalCandidates={[]} regionalFeatureCollection={null} onGeometryChange={setManualGeometry} onStatusChange={setStatus} allowNetwork={allowNetwork}
          onFinishBoundary={() => setMode('edit')} hideCancelAction hideUndoRedoActions
          onUndo={undoGeometry} onRedo={redoGeometry} canUndo={canUndo} canRedo={canRedo}
          onCancelDrawing={() => { setManualGeometry({ kind: 'none' }); setMode('boundary') }} /></Suspense></div>
        <p role="status" className="setup-map-status">{status}</p>
        <GeometryCoordinateEditor geometry={geometry} onChange={setManualGeometry} externalHistory inWizard />
        {upload?.feature_summaries && upload.feature_summaries.length > 1 ? <label>Field in this file<select value={selectedFeature} onChange={event => { try { chooseFeature(upload, event.target.value); setError('') } catch (cause) { setError((cause as Error).message) } }}>{upload.feature_summaries.map(feature => <option key={feature.id} value={feature.id}>{feature.label}</option>)}</select></label> : null}
        {uploadNote ? <p className="prefill-note">{uploadNote}</p> : null}
        {upload?.warnings?.map(warning => <p key={warning} className="prefill-note">{warning}</p>)}
      </div> : null}
      {step === 2 ? <div className="setup-review"><span className="eyebrow">Review field</span><h3>{name}</h3>
        <dl>
          {activeFarms.length ? <div><dt>Farm</dt><dd>{activeFarms.find(item => item.id === farmId)?.name || 'Unassigned'}</dd></div> : null}
          <div><dt>Crop for {season}</dt><dd>{crop || 'Not specified'}</dd></div>
          <div><dt>Boundary</dt><dd>{geometry.kind === 'polygon' ? `${geometry.points.length} boundary corners` : geometry.kind === 'geojson' ? `${geometry.geojson.type} · complete imported boundary` : 'Boundary required'}</dd></div>
          {hasPolygon ? <div><dt>Area</dt><dd>{Math.round((geometryAreaM2(geometry) ?? 0) / 4046.8564224).toLocaleString()} acres</dd></div> : null}</dl>
        {uploadNote ? <p className="prefill-note">{uploadNote}</p> : null}
      </div> : null}
    </div>
    <footer className="setup-footer"><button type="button" className="secondary-button" disabled={busy} onClick={() => step ? setStep(step - 1) : requestClose()}><ArrowLeft size={16} />{step ? 'Back' : 'Cancel'}</button>
      <span>Step {step + 1} of 3</span>
      <button type="button" className="primary-button" disabled={busy || !name.trim() || (step > 0 && (!hasPolygon || issue !== null))} onClick={() => step < 2 ? advanceStep() : void save()}>
        {busy ? 'Saving…' : step < 2 ? 'Continue' : 'Save field'}<ArrowRight size={16} /></button></footer>
  </WorkspaceDialog>
}
