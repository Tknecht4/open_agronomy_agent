import { useCallback, useEffect, useRef, useState } from 'react'
import { apiGet, apiPost } from '../api'
import { selectedConversation } from '../conversationSelection'
import {
  estimatePolygonAcres,
  fieldGeometryIssue,
  isUsableFieldGeometry,
  type FieldGeometry,
} from '../fieldGeometry'
import type { NewFieldDraft } from '../FieldSetupDialog'
import type { QuestionContextKind } from '../QuestionContextSummary'
import { powerCoverage } from '../weatherPresentation'
import {
  defaultQuestion,
  deviceRegionalPriors,
  emptyFieldProfile,
  emptyGeometry,
  fieldGeometryToGeoJson,
  fieldWeatherPoint,
  geometryForScenario,
  loadActiveStoredFieldId,
  loadStoredFields,
  persistActiveStoredFieldId,
  powerWindowDates,
  primaryRegionalCandidate,
  sameImageryCoordinates,
  sampleConversationKey,
  sampleProfiles,
  saveStoredFields,
  sessionForField,
  storedFieldConversationKey,
  type DemoFieldSavedResponse,
  type DemoFieldsResponse,
  type FieldProfile,
  type GeoPriors,
  type NasaPowerResponse,
  type NasaPowerState,
  type SampleProfile,
  type StoredField,
} from '../agronomyAppTypes'
import type { SessionRecord, Turn } from '../types'

export function useFieldWorkspaceState({
  networkMode,
  sessions,
  isAnalyzing,
  activeFieldRef: sharedActiveFieldRef,
  activeConversationKeyRef: sharedActiveConversationKeyRef,
  setSessionId,
  setTurns,
  setEvidenceTurnId,
  setMessage,
  setStatus,
  setError,
  leaveSubmissionView,
  onFieldCreatedNavigate,
}: {
  networkMode: 'online' | 'offline' | 'unknown'
  sessions: SessionRecord[]
  isAnalyzing: boolean
  activeFieldRef?: React.MutableRefObject<string>
  activeConversationKeyRef?: React.MutableRefObject<string>
  setSessionId: (id: string) => void
  setTurns: (turns: Turn[]) => void
  setEvidenceTurnId: (id: string) => void
  setMessage: (text: string) => void
  setStatus: (text: string) => void
  setError: (text: string) => void
  leaveSubmissionView: () => void
  onFieldCreatedNavigate: (hash: string) => void
}) {
  const [storedFields, setStoredFields] = useState<StoredField[]>([])
  const [fieldsHydrated, setFieldsHydrated] = useState(false)
  const [storedFieldRestoreAttempted, setStoredFieldRestoreAttempted] = useState(false)
  const [fieldStorageMode, setFieldStorageMode] = useState<'account_workspace' | 'device'>('device')
  const [activeFieldContextId, setActiveFieldContextId] = useState('')
  const [activeFieldConversationKey, setActiveFieldConversationKey] = useState(
    () => selectedConversation(loadActiveStoredFieldId() ? storedFieldConversationKey(loadActiveStoredFieldId()) : 'general'),
  )
  const [activeFieldRecordUpdatedAt, setActiveFieldRecordUpdatedAt] = useState('')
  const [chosenQuestionSeason, setQuestionSeason] = useState<number | null>(null)
  const [field, setField] = useState<FieldProfile>({ ...emptyFieldProfile })
  const [fieldName, setFieldName] = useState('')
  const [scenarioId, setScenarioId] = useState('')
  const [fieldGeometry, setFieldGeometry] = useState<FieldGeometry>(emptyGeometry)
  const [tempPointDraft, setTempPointDraft] = useState<FieldGeometry | null>(null)
  const [isPickingTempPoint, setIsPickingTempPoint] = useState(false)
  const [geoPriors, setGeoPriors] = useState<GeoPriors | null>(null)
  const [nasaPower, setNasaPower] = useState<NasaPowerState>({ status: 'idle' })
  const [boundaryStatus, setBoundaryStatus] = useState('Add a location when your question needs one.')
  const [isMapContextChecking, setIsMapContextChecking] = useState(false)
  const [savingField, setSavingField] = useState(false)
  const [newFieldFarmId, setNewFieldFarmId] = useState<string | null>(null)
  const [newFieldOpen, setNewFieldOpen] = useState(false)
  const [readinessContextRevision, setReadinessContextRevision] = useState(0)

  const internalActiveFieldRef = useRef(activeFieldContextId)
  const activeFieldRef = sharedActiveFieldRef || internalActiveFieldRef
  activeFieldRef.current = activeFieldContextId
  const internalActiveConversationKeyRef = useRef(activeFieldConversationKey)
  const activeConversationKeyRef = sharedActiveConversationKeyRef || internalActiveConversationKeyRef
  activeConversationKeyRef.current = activeFieldConversationKey
  const activeFieldRecordUpdatedAtRef = useRef(activeFieldRecordUpdatedAt)
  activeFieldRecordUpdatedAtRef.current = activeFieldRecordUpdatedAt
  const storedFieldsRef = useRef(storedFields)
  storedFieldsRef.current = storedFields
  const sessionsRef = useRef(sessions)
  sessionsRef.current = sessions
  const regionalLookupRequestRef = useRef(0)
  const nasaPowerRequestRef = useRef(0)

  const activeScenario: SampleProfile = sampleProfiles.find((sample) => sample.id === scenarioId)
    || { ...emptyFieldProfile, id: '', name: '', mlra: '', geometry: 'Location not set' }
  const mapGeometry = tempPointDraft || fieldGeometry
  const committedWeatherPoint = fieldWeatherPoint(fieldGeometry)
  const geometryReady = isUsableFieldGeometry(fieldGeometry)
  const savedField = storedFields.find((stored) => (stored.field_context_id || stored.id) === activeFieldContextId)
  const hasSavedFieldDetails = Boolean(savedField && savedField.storageMode !== 'device')
  const primaryGeoCandidate = primaryRegionalCandidate(geoPriors)
  const officialIntersections = geoPriors?.regional_intersections || []
  const officialLayerStatus = geoPriors?.official_layer_status || []
  const activeArea = (fieldGeometry.kind === 'polygon' || fieldGeometry.kind === 'geojson')
    ? String(Math.round(fieldGeometry.acres))
    : field.acres

  const questionContextKind: QuestionContextKind = activeFieldContextId
    ? savedField?.storageMode === 'device' ? 'device' : 'saved'
    : scenarioId ? 'example'
      : fieldName || fieldGeometry.kind !== 'none' || Object.values(field).some(Boolean) ? 'temporary' : 'general'

  const questionGeometryMatches = Boolean(savedField && (
    fieldGeometry.kind === 'none' && savedField.geometry.kind === 'none'
    || sameImageryCoordinates(savedField.geometry, fieldGeometry)
  ))
  const questionContextRequiresSave = Boolean(questionContextKind === 'saved' && savedField && (
    (['crop', 'region', 'jurisdiction', 'concern'] as const).some(key => field[key] !== savedField[key])
    || !questionGeometryMatches
  ))
  const questionContextEdited = Boolean(activeFieldContextId && savedField && (
    fieldName !== savedField.name
    || (Object.keys(emptyFieldProfile) as Array<keyof FieldProfile>).some(key => field[key] !== savedField[key])
    || !questionGeometryMatches
  ))

  const applyRecoveredFields = useCallback((payload: DemoFieldsResponse) => {
    setStoredFields((current) => [
      ...(payload.fields || []),
      ...current.filter((item) => item.storageMode === 'device'
        && !(payload.fields || []).some((serverField) => (serverField.field_context_id || serverField.id) === (item.field_context_id || item.id))),
    ])
    setFieldStorageMode('account_workspace')
    setFieldsHydrated(true)
  }, [])

  const refreshStoredFields = useCallback(async () => {
    try {
      const payload = await apiGet<DemoFieldsResponse>('/api/fields')
      const nextFields = payload.fields || []
      setStoredFields((current) => [
        ...nextFields,
        ...current.filter((item) => item.storageMode === 'device'
          && !nextFields.some((serverField) => (serverField.field_context_id || serverField.id) === (item.field_context_id || item.id))),
      ])
      setFieldStorageMode('account_workspace')
      setReadinessContextRevision((rev) => rev + 1)
      // Reconcile the active saved field if it was updated or deleted in Farms.
      const currentId = activeFieldRef.current
      if (currentId) {
        const updated = nextFields.find((item) => (item.field_context_id || item.id) === currentId)
        if (updated) {
          setActiveFieldRecordUpdatedAt(updated.updatedAt || updated.createdAt || '')
          setFieldName(updated.name)
          setField({
            crop: updated.crop,
            region: updated.region,
            jurisdiction: updated.jurisdiction,
            acres: updated.acres,
            concern: updated.concern,
            notes: updated.notes,
          })
          setFieldGeometry(updated.geometry.kind === 'polygon' && Array.isArray(updated.geometry.points)
            && !(Number.isFinite(updated.geometry.acres) && updated.geometry.acres > 0)
            ? { ...updated.geometry, acres: estimatePolygonAcres(updated.geometry.points) }
            : updated.geometry)
          setGeoPriors(updated.geoPriors || null)
        } else {
          const previous = storedFieldsRef.current.find((item) => (item.field_context_id || item.id) === currentId)
          if (previous?.storageMode !== 'device') {
            leaveSubmissionView()
            regionalLookupRequestRef.current += 1
            activeFieldRef.current = ''
            persistActiveStoredFieldId('')
            setActiveFieldContextId('')
            setActiveFieldRecordUpdatedAt('')
            setQuestionSeason(null)
            const generalKey = selectedConversation('general')
            const generalSession = sessionForField(sessionsRef.current, generalKey)
            setActiveFieldConversationKey(generalKey)
            setSessionId(generalSession?.session_id || '')
            setTurns(generalSession?.turns || [])
            setEvidenceTurnId('')
            setMessage('')
            setFieldName('')
            setField({ ...emptyFieldProfile })
            setFieldGeometry(emptyGeometry)
            setTempPointDraft(null)
            setIsPickingTempPoint(false)
            setGeoPriors(null)
            setNasaPower({ status: 'idle' })
            setBoundaryStatus('The selected field was deleted. Select another field or ask a general question.')
          }
        }
      }
    } catch (cause) {
      setError(String(cause))
    }
  }, [leaveSubmissionView, setError, setEvidenceTurnId, setMessage, setSessionId, setTurns])

  useEffect(() => {
    let active = true
    ;(async () => {
      try {
        const payload = await apiGet<DemoFieldsResponse>('/api/fields')
        if (!active) return
        setStoredFields([
          ...(payload.fields || []),
          ...loadStoredFields().filter((item) => item.storageMode === 'device'
            && !(payload.fields || []).some((serverField) => (serverField.field_context_id || serverField.id) === (item.field_context_id || item.id))),
        ])
        setFieldStorageMode('account_workspace')
      } catch {
        if (!active) return
        setStoredFields(loadStoredFields())
        setFieldStorageMode('device')
      } finally {
        if (active) setFieldsHydrated(true)
      }
    })()
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!fieldsHydrated) return
    saveStoredFields(
      fieldStorageMode === 'device' ? storedFields : storedFields.filter((stored) => stored.storageMode === 'device'),
    )
  }, [fieldStorageMode, fieldsHydrated, storedFields])

  const loadStoredField = useCallback((stored: StoredField) => {
    if (savingField) return
    leaveSubmissionView()
    const storedFieldId = stored.field_context_id || stored.id
    activeFieldRef.current = storedFieldId
    setQuestionSeason(null)
    setScenarioId('')
    regionalLookupRequestRef.current += 1
    const fieldConversationKey = selectedConversation(storedFieldConversationKey(storedFieldId))
    if (fieldConversationKey !== activeConversationKeyRef.current) setMessage('')
    activeConversationKeyRef.current = fieldConversationKey
    const matchingSession = sessionForField(sessions, fieldConversationKey, storedFieldId)
    setActiveFieldContextId(storedFieldId)
    persistActiveStoredFieldId(storedFieldId)
    setActiveFieldConversationKey(fieldConversationKey)
    setActiveFieldRecordUpdatedAt(stored.updatedAt || stored.createdAt || '')
    setSessionId(matchingSession?.session_id || '')
    setTurns(matchingSession?.turns || [])
    setEvidenceTurnId('')
    setField({
      crop: stored.crop,
      region: stored.region,
      jurisdiction: stored.jurisdiction,
      acres: stored.acres,
      concern: stored.concern,
      notes: stored.notes,
    })
    setFieldName(stored.name)
    setFieldGeometry(stored.geometry.kind === 'polygon' && Array.isArray(stored.geometry.points)
      && !(Number.isFinite(stored.geometry.acres) && stored.geometry.acres > 0)
      ? { ...stored.geometry, acres: estimatePolygonAcres(stored.geometry.points) }
      : stored.geometry)
    setTempPointDraft(null)
    setIsPickingTempPoint(false)
    const storedPriors = stored.geoPriors || null
    setGeoPriors(storedPriors && stored.storageMode !== 'account_workspace' ? deviceRegionalPriors(storedPriors) : storedPriors)
    setBoundaryStatus(`Loaded ${stored.name}.`)
  }, [leaveSubmissionView, savingField, sessions, setEvidenceTurnId, setMessage, setSessionId, setTurns])

  useEffect(() => {
    if (!fieldsHydrated || storedFieldRestoreAttempted || isAnalyzing || savingField) return
    if (activeFieldContextId || scenarioId) {
      setStoredFieldRestoreAttempted(true)
      return
    }
    const persistedFieldId = loadActiveStoredFieldId()
    if (!persistedFieldId) {
      setStoredFieldRestoreAttempted(true)
      return
    }
    const stored = storedFields.find((candidate) => (candidate.field_context_id || candidate.id) === persistedFieldId)
    if (!stored && fieldStorageMode === 'device') return
    setStoredFieldRestoreAttempted(true)
    if (!stored) {
      persistActiveStoredFieldId('')
      setActiveFieldConversationKey(selectedConversation('general'))
      return
    }
    loadStoredField(stored)
  }, [activeFieldContextId, fieldsHydrated, fieldStorageMode, isAnalyzing, loadStoredField, savingField, scenarioId, storedFieldRestoreAttempted, storedFields])

  const applyScenario = useCallback((id: string) => {
    if (savingField) return
    setQuestionSeason(null)
    leaveSubmissionView()
    regionalLookupRequestRef.current += 1
    const scenario = sampleProfiles.find((sample) => sample.id === id) || sampleProfiles[0]
    const fieldConversationKey = selectedConversation(sampleConversationKey(scenario.id))
    const matchingSession = sessionForField(sessions, fieldConversationKey)
    setScenarioId(scenario.id)
    setActiveFieldContextId('')
    persistActiveStoredFieldId('')
    setActiveFieldConversationKey(fieldConversationKey)
    setActiveFieldRecordUpdatedAt('')
    setSessionId(matchingSession?.session_id || '')
    setTurns(matchingSession?.turns || [])
    setEvidenceTurnId('')
    setField(scenario)
    setFieldName(scenario.name)
    setBoundaryStatus('Sample boundary loaded.')
    setFieldGeometry(geometryForScenario(scenario))
    setTempPointDraft(null)
    setIsPickingTempPoint(false)
    setGeoPriors(null)
    setMessage(defaultQuestion(scenario))
  }, [leaveSubmissionView, savingField, sessions, setEvidenceTurnId, setMessage, setSessionId, setTurns])

  const startNewField = useCallback(() => {
    if (savingField) return
    setQuestionSeason(null)
    leaveSubmissionView()
    setScenarioId('')
    regionalLookupRequestRef.current += 1
    setIsMapContextChecking(false)
    persistActiveStoredFieldId('')
    setActiveFieldContextId('')
    const generalKey = selectedConversation('general')
    const generalSession = sessionForField(sessions, generalKey)
    setActiveFieldConversationKey(generalKey)
    setActiveFieldRecordUpdatedAt('')
    setSessionId(generalSession?.session_id || '')
    setTurns(generalSession?.turns || [])
    setEvidenceTurnId('')
    setMessage('')
    setFieldName('')
    setField({ ...emptyFieldProfile })
    setFieldGeometry(emptyGeometry)
    setTempPointDraft(null)
    setIsPickingTempPoint(false)
    setGeoPriors(null)
    setNasaPower({ status: 'idle' })
    setBoundaryStatus('No field selected. Add a location when your question needs one.')
  }, [leaveSubmissionView, savingField, sessions, setEvidenceTurnId, setMessage, setSessionId, setTurns])

  const lookupRegionalContext = useCallback(async (geometryOverride?: FieldGeometry, fieldOverride?: FieldProfile) => {
    const requestId = ++regionalLookupRequestRef.current
    const geometryForLookup = geometryOverride || fieldGeometry
    const fieldForLookup = fieldOverride || field
    const lookupIssue = fieldGeometryIssue(geometryForLookup)
    if (lookupIssue) {
      setBoundaryStatus(lookupIssue)
      return
    }
    const geometryText = geometryForLookup.kind === 'point'
      ? `point ${geometryForLookup.point.lat} ${geometryForLookup.point.lon}`
      : geometryForLookup.kind === 'polygon'
        ? `boundary ${geometryForLookup.points.length} vertices ${Math.round(geometryForLookup.acres)} acres`
        : ''
    const locationText = [
      fieldForLookup.jurisdiction,
      fieldForLookup.region,
      fieldForLookup.crop,
      fieldForLookup.concern,
      geometryText,
    ].filter(Boolean).join(' ')
    const geometry = fieldGeometryToGeoJson(geometryForLookup)
    setIsMapContextChecking(true)
    setBoundaryStatus('Checking official regional layers…')
    setStatus('Intersecting regional layers')
    try {
      const priors = await apiPost<GeoPriors>('/api/geo/priors', { location_text: locationText, geometry })
      if (requestId !== regionalLookupRequestRef.current) return
      setGeoPriors(priors)
      const candidate = primaryRegionalCandidate(priors)
      setBoundaryStatus(
        candidate
          ? `Regional context refreshed: ${candidate.system} ${candidate.code} matched. Regional context remains a prior; field applicability requires review.`
          : 'Regional context refreshed: no regional candidate matched.',
      )
      setStatus('Regional context ready')
    } catch (err) {
      if (requestId !== regionalLookupRequestRef.current) return
      setStatus('Needs attention')
      setBoundaryStatus('Could not refresh regional context. Review the error and retry.')
      setError(String((err as Error).message || err))
    } finally {
      if (requestId === regionalLookupRequestRef.current) setIsMapContextChecking(false)
    }
  }, [field, fieldGeometry, setError, setStatus])

  useEffect(() => {
    const scenario = sampleProfiles.find((sample) => sample.id === scenarioId)
    if (!scenario || activeFieldContextId) return
    const geometry = geometryForScenario(scenario)
    if (geometry.kind !== 'none') void lookupRegionalContext(geometry, scenario)
  }, [scenarioId]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    nasaPowerRequestRef.current += 1
    setNasaPower({ status: 'idle' })
    return () => { nasaPowerRequestRef.current += 1 }
  }, [networkMode, activeFieldContextId, scenarioId, committedWeatherPoint?.lat, committedWeatherPoint?.lon])

  const requestNasaPower = useCallback(async () => {
    if (networkMode !== 'online' || !committedWeatherPoint) return
    const requestId = ++nasaPowerRequestRef.current
    const { start, end } = powerWindowDates()
    setNasaPower({ status: 'loading' })
    try {
      const payload = await apiPost<NasaPowerResponse>('/api/tools/weather-power', {
        lat: committedWeatherPoint.lat,
        lon: committedWeatherPoint.lon,
        start,
        end,
        parameters: ['T2M', 'PRECTOTCORR', 'WS2M'],
      })
      if (requestId !== nasaPowerRequestRef.current) return
      const coverage = powerCoverage(payload)
      setNasaPower({
        status: coverage.status,
        payload,
        message: coverage.hasData ? undefined : 'No usable weather observations have been published for this window yet.',
      })
    } catch (err) {
      if (requestId !== nasaPowerRequestRef.current) return
      setNasaPower({ status: 'error', message: String((err as Error).message || err) })
    }
  }, [committedWeatherPoint, networkMode])

  // Temporary point picker for ad-hoc Questions without a saved field.
  const beginTemporaryPoint = useCallback(() => {
    if (isAnalyzing || activeFieldContextId) return
    setIsPickingTempPoint(true)
    setTempPointDraft(fieldGeometry.kind === 'point' ? fieldGeometry : emptyGeometry)
    setBoundaryStatus('Click the map to place a temporary point for this question.')
  }, [activeFieldContextId, fieldGeometry, isAnalyzing])

  const onTemporaryPointChange = useCallback((geometry: FieldGeometry) => {
    if (!isPickingTempPoint) return
    setTempPointDraft(geometry)
    setBoundaryStatus('Temporary point selected. Apply point or cancel.')
  }, [isPickingTempPoint])

  const cancelTemporaryPoint = useCallback(() => {
    setTempPointDraft(null)
    setIsPickingTempPoint(false)
    setBoundaryStatus('Temporary point cancelled.')
  }, [])

  const applyTemporaryPoint = useCallback(async () => {
    if (!tempPointDraft || tempPointDraft.kind !== 'point') return
    const pointGeometry = tempPointDraft
    setFieldGeometry(pointGeometry)
    setTempPointDraft(null)
    setIsPickingTempPoint(false)
    setBoundaryStatus('Temporary point set for this question.')
    await lookupRegionalContext(pointGeometry)
  }, [lookupRegionalContext, tempPointDraft])

  const createFieldFromDraft = useCallback(async (draft: NewFieldDraft) => {
    if (!fieldsHydrated) throw new Error('Field storage is still connecting. Please wait before saving.')
    setSavingField(true)
    try {
      const targetFarmId = draft.farmId !== undefined ? draft.farmId : newFieldFarmId
      const sourceBoundary = draft.geometry.kind === 'none'
        ? 'No location or boundary supplied; regional map context and imagery are unavailable.'
        : 'User-entered location. Calculated area and regional maps are context, not a survey or field measurement.'
      const payload = {
        operationId: draft.operationId,
        season: draft.season,
        name: draft.name,
        field: {
          crop: draft.crop,
          region: draft.region,
          jurisdiction: draft.jurisdiction,
          concern: draft.concern,
          acres: draft.acres,
          notes: draft.notes,
        },
        farmId: targetFarmId,
        geometry: draft.geometry,
        regionalContext: '',
        geoPriors: null,
        sourceBoundary,
        ...(draft.boundaryImport ? { boundaryImport: draft.boundaryImport } : {}),
      }
      let saved: StoredField
      if (fieldStorageMode === 'account_workspace') {
        saved = (await apiPost<DemoFieldSavedResponse>('/api/fields', payload)).field
      } else {
        saved = {
          ...draft,
          id: globalThis.crypto?.randomUUID?.() || `local-${Date.now()}`,
          createdAt: new Date().toISOString(),
          storageMode: 'device',
          regionalContext: '',
          geoPriors: null,
          sourceBoundary,
        }
      }
      setStoredFields(current => [saved, ...current])
      loadStoredField(saved)
      setNewFieldOpen(false)
      const savedId = saved.field_context_id || saved.id
      onFieldCreatedNavigate(`#farms?season=${draft.season}&field=${encodeURIComponent(savedId)}${targetFarmId ? `&farm=${encodeURIComponent(targetFarmId)}` : ''}`)
      setNewFieldFarmId(null)
    } finally {
      setSavingField(false)
    }
  }, [fieldStorageMode, fieldsHydrated, loadStoredField, newFieldFarmId, onFieldCreatedNavigate])

  return {
    storedFields,
    fieldsHydrated,
    fieldStorageMode,
    activeFieldContextId,
    activeFieldConversationKey,
    setActiveFieldConversationKey,
    activeFieldRecordUpdatedAt,
    activeFieldRef,
    activeConversationKeyRef,
    activeFieldRecordUpdatedAtRef,
    chosenQuestionSeason,
    setQuestionSeason,
    field,
    fieldName,
    scenarioId,
    activeScenario,
    fieldGeometry,
    mapGeometry,
    isPickingTempPoint,
    tempPointDraft,
    geoPriors,
    nasaPower,
    boundaryStatus,
    setBoundaryStatus,
    isMapContextChecking,
    savingField,
    newFieldFarmId,
    setNewFieldFarmId,
    newFieldOpen,
    setNewFieldOpen,
    readinessContextRevision,
    setReadinessContextRevision,
    savedField,
    hasSavedFieldDetails,
    primaryGeoCandidate,
    officialIntersections,
    officialLayerStatus,
    activeArea,
    committedWeatherPoint,
    geometryReady,
    questionContextKind,
    questionContextEdited,
    questionContextRequiresSave,
    setStoredFieldRestoreAttempted,
    applyRecoveredFields,
    refreshStoredFields,
    loadStoredField,
    applyScenario,
    startNewField,
    createFieldFromDraft,
    lookupRegionalContext,
    requestNasaPower,
    beginTemporaryPoint,
    onTemporaryPointChange,
    cancelTemporaryPoint,
    applyTemporaryPoint,
    loadActiveStoredFieldId,
  }
}
