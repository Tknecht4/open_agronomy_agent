import { useEffect, useRef, useState } from 'react'
import { Pencil, Redo2, SlidersHorizontal, Trash2, Undo2, Upload } from 'lucide-react'
import { apiDelete, apiGet, apiPatch, apiUpload } from './api'
import { boundaryImportFromUpload, type BoundaryImportSnapshot } from './boundaryImport'
import { readableError, fieldArea } from './farmTypes'
import {
  fieldBoundaryIssue,
  hasEditableBoundary,
  isBoundaryGeometry,
  sameFieldGeometry,
  type FieldGeometry,
  type MapMode,
} from './fieldGeometry'
import { importedFieldGeometry } from './FieldSetupDialog'
import { GeometryCoordinateEditor } from './GeometryCoordinateEditor'

type StoredFieldRecord = {
  id: string
  field_context_id?: string
  name: string
  crop: string
  region: string
  jurisdiction: string
  acres: string
  concern: string
  notes: string
  geometry: FieldGeometry
  regionalContext?: string
  geoPriors?: unknown
  sourceBoundary?: string | null
  boundaryImport?: BoundaryImportSnapshot | null
  updatedAt?: string
}

type UploadFeature = {
  id: string
  label: string
  acres: number
  geometry_type?: string
  properties?: Record<string, unknown>
}

type UploadGeometry = {
  type: string
  coordinates?: unknown
  geometry?: { type: string; coordinates?: unknown }
}

type UploadGeoFeature = {
  type: 'Feature'
  id?: string
  geometry: UploadGeometry
  properties?: Record<string, unknown>
}

type BoundaryUploadPayload = {
  import_receipt?: BoundaryImportSnapshot['import_receipt']
  coordinate_reference?: Record<string, unknown>
  geometry: UploadGeometry
  filename: string
  feature_count?: number
  warnings?: string[]
  selected_feature_id?: string
  feature_summaries?: UploadFeature[]
  feature_collection?: { type: 'FeatureCollection'; features: UploadGeoFeature[] }
}

const ACRES_TO_M2 = 4046.8564224

export function FieldInlineEditor({
  fieldId,
  initialName,
  initialGeometry,
  unit,
  mode,
  draftGeometry,
  draftStatus,
  canUndo = false,
  canRedo = false,
  onUndo,
  onRedo,
  onModeChange,
  onDraftGeometryChange,
  onDraftStatusChange,
  onBusyChange,
  onFocusMap,
  onSaved,
  onDeleted,
  onCancel,
}: {
  fieldId: string
  initialName: string
  initialGeometry: FieldGeometry
  unit: 'ac' | 'ha'
  mode: MapMode
  draftGeometry: FieldGeometry
  draftStatus: string
  canUndo?: boolean
  canRedo?: boolean
  onUndo?: () => void
  onRedo?: () => void
  onModeChange: (mode: MapMode) => void
  onDraftGeometryChange: (geometry: FieldGeometry) => void
  onDraftStatusChange: (status: string) => void
  onBusyChange?: (busy: boolean) => void
  onFocusMap: () => void
  onSaved: () => void
  onDeleted: () => void
  onCancel: () => void
}) {
  const [record, setRecord] = useState<StoredFieldRecord | null>(null)
  const [loadingRecord, setLoadingRecord] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [name, setName] = useState(initialName)
  const [upload, setUpload] = useState<BoundaryUploadPayload | null>(null)
  const [selectedFeature, setSelectedFeature] = useState('')
  const [uploadNote, setUploadNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const mountedRef = useRef(true)
  const uploadRequestRef = useRef(0)
  const uploadedGeometryRef = useRef<FieldGeometry | null>(null)

  const loadCurrentRecord = async () => {
    setLoadingRecord(true)
    setLoadError('')
    try {
      const payload = await apiGet<{ fields?: StoredFieldRecord[] }>('/api/fields')
      if (!mountedRef.current) return
      const match = (payload.fields || []).find(item => (item.field_context_id || item.id) === fieldId)
      if (!match) {
        setLoadError('This field record was not found in the local workspace. Reload the farm list and try again.')
        return
      }
      setRecord(match)
      setName(match.name || initialName)
    } catch (cause) {
      if (mountedRef.current) setLoadError(readableError(cause))
    } finally {
      if (mountedRef.current) setLoadingRecord(false)
    }
  }

  useEffect(() => {
    mountedRef.current = true
    void loadCurrentRecord()
    return () => {
      mountedRef.current = false
      uploadRequestRef.current += 1
      onBusyChange?.(false)
    }
  }, [fieldId])

  useEffect(() => {
    onBusyChange?.(busy)
  }, [busy, onBusyChange])

  useEffect(() => {
    if (uploadedGeometryRef.current !== null && !sameFieldGeometry(uploadedGeometryRef.current, draftGeometry)) {
      uploadedGeometryRef.current = null
      setUpload(null)
      setSelectedFeature('')
      setUploadNote('')
    }
  }, [draftGeometry])

  const clearUploadProvenance = () => {
    uploadRequestRef.current += 1
    uploadedGeometryRef.current = null
    setUpload(null)
    setSelectedFeature('')
    setUploadNote('')
  }

  const updateManualGeometry = (next: FieldGeometry) => {
    if (busy) return
    clearUploadProvenance()
    setError('')
    onDraftGeometryChange(next)
  }

  const chooseFeature = (payload: BoundaryUploadPayload, id: string) => {
    const features = payload.feature_collection?.features
    const selected = features?.find(feature => String(feature.id ?? '') === id)
      || (features?.length === 1 && !id ? features[0] : undefined)
    if (features?.length && !selected) {
      throw new Error('The selected field was not found in this upload. Choose another feature or import again.')
    }
    if (!features?.length && (payload.feature_count || payload.feature_summaries?.length || 0) > 1) {
      throw new Error('This file contains multiple fields, but their boundaries are unavailable. Import one field at a time.')
    }
    const next = importedFieldGeometry(selected?.geometry || payload.geometry)
    if (!isBoundaryGeometry(next)) {
      throw new Error('A polygon boundary is required. Point-only features cannot be used as a field boundary.')
    }
    uploadedGeometryRef.current = structuredClone(next)
    onDraftGeometryChange(next)
    onModeChange('edit')
    setSelectedFeature(id)
    const label = payload.feature_summaries?.find(feature => feature.id === id)?.label
    setUploadNote(`Imported from ${payload.filename}${label ? ` · ${label}` : ''}. Review on the map before saving.`)
    onDraftStatusChange('Imported boundary ready to review or refine on the map.')
  }

  const importFile = async (file?: File) => {
    if (!file) return
    const requestId = ++uploadRequestRef.current
    setBusy(true)
    setError('')
    try {
      const form = new FormData()
      form.append('file', file)
      const payload = await apiUpload<BoundaryUploadPayload>('/api/geo/boundary-upload?intersect=false', form)
      if (!mountedRef.current || requestId !== uploadRequestRef.current) return
      chooseFeature(payload, payload.selected_feature_id || payload.feature_summaries?.[0]?.id || '')
      setUpload(payload)
    } catch (cause) {
      if (mountedRef.current && requestId === uploadRequestRef.current) {
        setError(readableError(cause))
      }
    } finally {
      if (mountedRef.current && requestId === uploadRequestRef.current) {
        setBusy(false)
      }
    }
  }

  const hasPolygonDraft = isBoundaryGeometry(draftGeometry)
  const hasEditablePolygon = hasEditableBoundary(draftGeometry)
  const geometryIssue = fieldBoundaryIssue(draftGeometry)
  const baselineGeometry = record?.geometry || initialGeometry
  const geometryChanged = !sameFieldGeometry(baselineGeometry, draftGeometry)
  const canSave = !busy && !loadingRecord && !loadError && Boolean(record) && Boolean(name.trim()) && hasEditablePolygon && geometryIssue === null

  const save = async () => {
    if (!canSave || !record) return
    setBusy(true)
    setError('')
    try {
      const selectedSummary = upload?.feature_summaries?.find(feature => feature.id === selectedFeature) || null
      const uploadMatchesDraft = uploadedGeometryRef.current !== null && sameFieldGeometry(uploadedGeometryRef.current, draftGeometry)
      const uploadedBoundaryImport = uploadMatchesDraft ? boundaryImportFromUpload(upload, selectedSummary) : undefined
      const nextAcres = String(Math.round(draftGeometry.acres))
      const sourceBoundary = record.sourceBoundary || 'User-entered boundary. Calculated area and regional maps are context, not a survey or field measurement.'
      const payload: Record<string, unknown> = {
        name: name.trim(),
        field: {
          crop: record.crop || '',
          region: record.region || '',
          jurisdiction: record.jurisdiction || '',
          acres: nextAcres,
          concern: record.concern || '',
          notes: uploadMatchesDraft && uploadNote ? [record.notes, uploadNote].filter(Boolean).join('\n').slice(0, 1000) : (record.notes || ''),
        },
        geometry: draftGeometry,
        regionalContext: geometryChanged ? '' : (record.regionalContext || ''),
        geoPriors: geometryChanged ? null : (record.geoPriors ?? null),
        sourceBoundary,
        expectedUpdatedAt: record.updatedAt || undefined,
      }
      // Only send a newly uploaded boundaryImport; omitting it lets the server preserve
      // existing lineage on metadata-only edits or mark it superseded on geometry edits.
      if (uploadedBoundaryImport) {
        payload.boundaryImport = uploadedBoundaryImport
      }
      await apiPatch(`/api/fields/${encodeURIComponent(fieldId)}`, payload)
      if (mountedRef.current) onSaved()
    } catch (cause) {
      if (mountedRef.current) setError(readableError(cause))
    } finally {
      if (mountedRef.current) setBusy(false)
    }
  }

  const removeField = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await apiDelete(`/api/fields/${encodeURIComponent(fieldId)}`)
      if (mountedRef.current) onDeleted()
    } catch (cause) {
      if (mountedRef.current) {
        setError(readableError(cause))
        setConfirmDelete(false)
      }
    } finally {
      if (mountedRef.current) setBusy(false)
    }
  }

  return (
    <section className="field-inline-editor" aria-label="Edit field and boundary">
      <div className="field-inline-sticky-bar">
        <div className="field-inline-editor-header">
          <h3>Edit field &amp; boundary</h3>
        </div>
        <div className="field-inline-actions">
          <button type="button" className="primary-button" disabled={!canSave} onClick={() => void save()}>
            {busy ? 'Saving…' : 'Save changes'}
          </button>
          <button type="button" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
        </div>
      </div>

      <p className="field-inline-intro">Update the field name or refine its boundary directly on the farm map. Saving creates a new geometry revision.</p>

      {loadError ? (
        <div role="alert" className="farm-error">
          {loadError}
          <button type="button" onClick={() => void loadCurrentRecord()}>Retry</button>
        </div>
      ) : null}
      {error ? <p role="alert" className="farm-error">{error}</p> : null}

      <label className="field-inline-name">
        Field name
        <input
          aria-label="Field name"
          value={name}
          maxLength={160}
          disabled={busy || loadingRecord}
          onChange={event => setName(event.target.value)}
        />
      </label>

      {!hasPolygonDraft ? (
        <div role="status" className="field-inline-legacy-notice">
          {draftGeometry.kind === 'point'
            ? `This field has a legacy point location (${draftGeometry.point.lat.toFixed(5)}, ${draftGeometry.point.lon.toFixed(5)}). Fields now require a polygon boundary — draw a boundary on the map or import one to save changes.`
            : 'This field does not have a polygon boundary yet. Draw a boundary on the map or import one to save changes.'}
        </div>
      ) : null}

      <div className="field-inline-tools" role="group" aria-label="Boundary editing tools">
        <button
          type="button"
          disabled={busy || !hasEditablePolygon}
          aria-pressed={mode === 'edit'}
          onClick={() => {
            setError('')
            onModeChange('edit')
            onDraftStatusChange('Drag corners to reshape, drag midpoints or click an edge to add a corner, or right-click / Shift-click a corner to remove it.')
            onFocusMap()
          }}
        >
          <SlidersHorizontal size={15} aria-hidden="true" />
          Edit vertices
        </button>
        <button
          type="button"
          disabled={busy}
          aria-pressed={mode === 'boundary'}
          onClick={() => {
            clearUploadProvenance()
            setError('')
            onDraftGeometryChange({ kind: 'none' })
            onModeChange('boundary')
            onDraftStatusChange('Click around the field edge on the map. Click the first corner or Finish after three corners.')
            onFocusMap()
          }}
        >
          <Pencil size={15} aria-hidden="true" />
          Draw new boundary
        </button>
        <label className="field-inline-upload">
          <Upload size={15} aria-hidden="true" />
          Import boundary
          <input
            type="file"
            aria-label="Import replacement boundary"
            accept=".geojson,.json,.zip,.gpkg"
            disabled={busy}
            onChange={event => {
              void importFile(event.target.files?.[0])
              event.target.value = ''
            }}
          />
        </label>
        {onUndo ? (
          <button
            type="button"
            disabled={busy || !canUndo}
            onClick={() => {
              setError('')
              onUndo()
            }}
          >
            <Undo2 size={15} aria-hidden="true" />
            Undo
          </button>
        ) : null}
        {onRedo ? (
          <button
            type="button"
            disabled={busy || !canRedo}
            onClick={() => {
              setError('')
              onRedo()
            }}
          >
            <Redo2 size={15} aria-hidden="true" />
            Redo
          </button>
        ) : null}
      </div>

      <div className="field-inline-summary" aria-live="polite">
        <strong>
          {draftGeometry.kind === 'polygon'
            ? `Boundary · ${draftGeometry.points.length} corners · ${fieldArea(draftGeometry.acres * ACRES_TO_M2, unit)}`
            : draftGeometry.kind === 'geojson'
              ? `${draftGeometry.geojson.type} boundary · ${fieldArea(draftGeometry.acres * ACRES_TO_M2, unit)}`
              : draftGeometry.kind === 'point'
                ? `Legacy point · ${draftGeometry.point.lat.toFixed(5)}, ${draftGeometry.point.lon.toFixed(5)}`
                : 'Boundary required'}
        </strong>
        {draftStatus ? <small>{draftStatus}</small> : null}
        {geometryIssue && hasPolygonDraft ? <p role="alert" className="farm-error">{geometryIssue}</p> : null}
      </div>

      {upload?.feature_summaries && upload.feature_summaries.length > 1 ? (
        <label className="field-inline-feature-select">
          Feature in uploaded file
          <select
            value={selectedFeature}
            disabled={busy}
            onChange={event => {
              try {
                chooseFeature(upload, event.target.value)
                setError('')
              } catch (cause) {
                setError(readableError(cause))
              }
            }}
          >
            {upload.feature_summaries.map(feature => (
              <option key={feature.id} value={feature.id}>{feature.label}</option>
            ))}
          </select>
        </label>
      ) : null}
      {uploadNote ? <p className="farm-network-note">{uploadNote}</p> : null}
      {upload?.warnings?.map(warning => <p key={warning} className="farm-network-note">{warning}</p>)}

      <GeometryCoordinateEditor
        geometry={draftGeometry}
        onChange={updateManualGeometry}
      />

      <div className="field-inline-danger">
        {!confirmDelete ? (
          <button type="button" className="field-inline-delete-trigger" disabled={busy} onClick={() => setConfirmDelete(true)}>
            <Trash2 size={14} aria-hidden="true" />
            Delete field
          </button>
        ) : (
          <div className="field-inline-delete-confirm" role="alertdialog" aria-label="Delete field?">
            <p>Remove <strong>{name.trim() || initialName}</strong> from your farms? Historical answer records stay retained.</p>
            <div className="field-inline-actions">
              <button type="button" disabled={busy} onClick={() => setConfirmDelete(false)}>Keep field</button>
              <button type="button" className="danger" disabled={busy} onClick={() => void removeField()}>
                {busy ? 'Deleting…' : 'Delete field'}
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  )
}
