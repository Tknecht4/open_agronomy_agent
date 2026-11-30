import { Fragment, Suspense, useEffect, useState, type Dispatch, type FormEvent, type RefObject, type SetStateAction } from 'react'
import './QuestionsWorkspace.css'
import {
  Archive,
  ArrowUpRight,
  BookOpen,
  CloudSun,
  Columns2,
  Layers3,
  Map as MapIcon,
  MapPin,
  MessageSquareText,
  Pencil,
  Plus,
  RefreshCw,
  Send,
  Upload,
} from 'lucide-react'
import { AnswerContextDisclosure, AnswerOriginLabel, FormattedAnswer, StreamProgressPanel } from './AnswerRendering'
import { retainedDraftHitTokenLimit } from './answerExecutionOrigin'
import { ConversationRuntimeStatus } from './ConversationRuntimeStatus'
import { estimatePolygonAcres, type FieldGeometry, type FieldPoint } from './fieldGeometry'
import type { FieldAnswerCapability, RuntimeAccess } from './fieldRuntimeAvailability'
import { ModelSettings, type ModelProfile } from './ModelSettings'
import {
  downloadPhase6OfflineStorageRecovery,
  type Phase6OfflineStorageRepairDetail,
} from './offlineStorageRepair'
import { QuestionContextSummary, type QuestionContextKind } from './QuestionContextSummary'
import { recoverableLazy as lazy } from './WorkspaceSectionBoundary'
import { formatUtcDateRange, powerCoverage } from './weatherPresentation'
import type { TurnReadiness } from './turnReadiness'
import {
  cleanSessionTitle,
  powerMetricValue,
  sampleProfiles,
  type FieldProfile,
  type GeoPriorCandidate,
  type GeoPriors,
  type NasaPowerState,
  type StoredField,
  type StreamProgressStep,
} from './agronomyAppTypes'
import type { SessionRecord, Turn } from './types'

const LeafletFieldMap = lazy(() => import('./LeafletFieldMap').then((module) => ({ default: module.LeafletFieldMap })), 'Field map')
const noopGeometryChange = (_geometry: FieldGeometry) => undefined
const ACRES_PER_M2 = 1 / 4046.8564224

const resolveFieldAcres = (boundaryAreaM2: number | null | undefined, geometry: FieldGeometry): number | null => {
  if (typeof boundaryAreaM2 === 'number' && Number.isFinite(boundaryAreaM2) && boundaryAreaM2 > 0) {
    return boundaryAreaM2 * ACRES_PER_M2
  }
  if ((geometry.kind === 'polygon' || geometry.kind === 'geojson') && Number.isFinite(geometry.acres) && geometry.acres > 0) {
    return geometry.acres
  }
  if (geometry.kind === 'polygon') {
    const estimated = estimatePolygonAcres(geometry.points)
    return estimated > 0 ? estimated : null
  }
  return null
}

export function QuestionsWorkspace({
  workspaceView,
  setWorkspaceView,
  wideWorkspace,
  fieldsHydrated,
  savingField,
  isAnalyzing,
  loadingConversation,
  networkMode,
  runtimeAccess,
  answerCapability,
  storedFields,
  activeFieldContextId,
  scenarioId,
  fieldName,
  field,
  boundaryAreaM2,
  questionSeason,
  hasSavedFieldDetails,
  geometryReady,
  isMapContextChecking,
  boundaryStatus,
  geoPriors,
  primaryGeoCandidate,
  committedWeatherPoint,
  nasaPower,
  onRequestNasaPower,
  onSelectStoredField,
  onSelectScenario,
  onStartNewField,
  onOpenNewField,
  onOpenFieldDetails,
  onOpenMapInsights,
  onManageDataPacks,
  onMapLayersChange,
  onMapStatusChange,
  questionContextKind,
  questionContextEdited,
  questionContextRequiresSave,
  fieldGeometry,
  sessionId,
  generalConversations,
  fieldConversations,
  generalConversationLabels,
  fieldConversationLabels,
  conversationBaseKey,
  onOpenSavedConversation,
  onRenameConversation,
  onArchiveConversation,
  onResetChat,
  onRefreshConversation,
  onRecoverRuntime,
  latestTurn,
  turns,
  visibleTurnCount,
  onShowMoreTurns,
  pendingQuestion,
  streamProgress,
  streamDraft,
  selectedModelReady,
  selectedModelProfile,
  currentReadiness,
  checkingTurnReadiness,
  showModelReadinessNotice,
  questionModelReady,
  offlineStorageRepair,
  onDismissStorageRepair,
  message,
  setMessage,
  selectedImagery,
  onRemoveImagery,
  privateKnowledgeCount,
  onOpenSources,
  modelProfiles,
  modelId,
  onSelectModel,
  onModelProfilesChange,
  onSendQuestion,
  onOpenEvidence,
  conversationThreadRef,
  latestAssistantMessageRef,
  questionInputRef,
  followConversationRef,
}: {
  workspaceView: 'chat' | 'split' | 'map'
  setWorkspaceView: (view: 'chat' | 'split' | 'map') => void
  wideWorkspace: boolean
  fieldsHydrated: boolean
  savingField: boolean
  isAnalyzing: boolean
  loadingConversation: boolean
  networkMode: 'online' | 'offline' | 'unknown'
  runtimeAccess: RuntimeAccess
  answerCapability: FieldAnswerCapability
  storedFields: StoredField[]
  activeFieldContextId: string
  scenarioId: string
  fieldName: string
  field: FieldProfile
  boundaryAreaM2?: number | null
  questionSeason: number | null
  hasSavedFieldDetails: boolean
  geometryReady: boolean
  isMapContextChecking: boolean
  boundaryStatus: string
  geoPriors: GeoPriors | null
  primaryGeoCandidate: GeoPriorCandidate | null
  committedWeatherPoint: FieldPoint | null
  nasaPower: NasaPowerState
  onRequestNasaPower: () => void
  onSelectStoredField: (field: StoredField) => void
  onSelectScenario: (id: string) => void
  onStartNewField: () => void
  onOpenNewField: () => void
  onOpenFieldDetails: () => void
  onOpenMapInsights: () => void
  onManageDataPacks?: () => void
  onMapLayersChange: (layers: string[]) => void
  onMapStatusChange: (status: string) => void
  questionContextKind: QuestionContextKind
  questionContextEdited: boolean
  questionContextRequiresSave: boolean
  fieldGeometry: FieldGeometry
  sessionId: string
  generalConversations: SessionRecord[]
  fieldConversations: SessionRecord[]
  generalConversationLabels: Map<string, string>
  fieldConversationLabels: Map<string, string>
  conversationBaseKey: string
  onOpenSavedConversation: (id: string) => void
  onRenameConversation: (id: string, title: string) => Promise<void>
  onArchiveConversation: (id: string) => Promise<void>
  onResetChat: () => void
  onRefreshConversation: () => void
  onRecoverRuntime: () => void
  latestTurn: Turn | null
  turns: Turn[]
  visibleTurnCount: number
  onShowMoreTurns: () => void
  pendingQuestion: string
  streamProgress: StreamProgressStep[]
  streamDraft: string
  selectedModelReady: boolean
  selectedModelProfile: ModelProfile | undefined
  currentReadiness: TurnReadiness | null
  checkingTurnReadiness: boolean
  showModelReadinessNotice: boolean
  questionModelReady: boolean
  offlineStorageRepair: Phase6OfflineStorageRepairDetail | null
  onDismissStorageRepair: () => void
  message: string
  setMessage: (text: string) => void
  selectedImagery: { jobId: string; season?: number } | undefined
  onRemoveImagery: () => void
  privateKnowledgeCount: number
  onOpenSources: () => void
  modelProfiles: ModelProfile[]
  modelId: string
  onSelectModel: (id: string) => void
  onModelProfilesChange: Dispatch<SetStateAction<ModelProfile[]>>
  onSendQuestion: (event: FormEvent) => void
  onOpenEvidence: (turnId: string) => void
  conversationThreadRef: RefObject<HTMLDivElement | null>
  latestAssistantMessageRef: RefObject<HTMLElement | null>
  questionInputRef: RefObject<HTMLTextAreaElement | null>
  followConversationRef: React.MutableRefObject<boolean>
}) {
  const [mapFocusRequest, setMapFocusRequest] = useState(0)
  const [renamingSessionId, setRenamingSessionId] = useState('')
  const [renameDraft, setRenameDraft] = useState('')
  const [archivingSessionId, setArchivingSessionId] = useState('')
  const [sessionActionBusy, setSessionActionBusy] = useState(false)

  const nasaCoverage = powerCoverage(nasaPower.payload)
  const requestedWeatherRange = formatUtcDateRange(nasaPower.payload?.start, nasaPower.payload?.end)
  const fieldAcres = resolveFieldAcres(boundaryAreaM2, fieldGeometry)
  const isGeneralOverview = fieldGeometry.kind === 'none' && !activeFieldContextId && !scenarioId
  const hasSelectedField = Boolean(activeFieldContextId || scenarioId || fieldName.trim())
  const mapAreaSummary = fieldAcres !== null
    ? `${fieldAcres.toLocaleString(undefined, { maximumFractionDigits: 1 })} ac`
    : field.acres.trim()
      ? `${field.acres.trim()} ac`
      : ''
  const mapSubtitle = hasSelectedField
    ? [field.region.trim(), field.jurisdiction.trim(), field.crop.trim(), mapAreaSummary].filter(Boolean).join(' · ')
    : 'Select a field to focus the map.'
  const mapVisible = workspaceView === 'map' || (workspaceView === 'split' && wideWorkspace)
  const [mapMounted, setMapMounted] = useState(mapVisible)

  useEffect(() => {
    if (mapVisible) setMapMounted(true)
  }, [mapVisible])

  useEffect(() => {
    setRenamingSessionId('')
    setArchivingSessionId('')
  }, [sessionId])

  useEffect(() => {
    if (!mapVisible || fieldGeometry.kind === 'none') return
    const frame = window.requestAnimationFrame(() => setMapFocusRequest((current) => current + 1))
    return () => window.cancelAnimationFrame(frame)
  }, [mapVisible, workspaceView, wideWorkspace, fieldGeometry.kind])
  const visibleSessions = [...generalConversations, ...fieldConversations]
  const activeSavedSession = sessionId ? visibleSessions.find((item) => item.session_id === sessionId) : undefined
  const runtimeHealthy = answerCapability.canGenerateAnswer && selectedModelReady && !showModelReadinessNotice && runtimeAccess !== 'unavailable'
  const canSubmit = !isAnalyzing && !savingField && !loadingConversation && fieldsHydrated
    && !questionContextRequiresSave && Boolean(message.trim()) && answerCapability.canGenerateAnswer && questionModelReady

  const submitRename = async (event: FormEvent) => {
    event.preventDefault()
    if (!renamingSessionId || !renameDraft.trim() || sessionActionBusy) return
    setSessionActionBusy(true)
    try {
      await onRenameConversation(renamingSessionId, renameDraft.trim())
      setRenamingSessionId('')
    } finally {
      setSessionActionBusy(false)
    }
  }

  const confirmArchive = async () => {
    if (!archivingSessionId || sessionActionBusy) return
    setSessionActionBusy(true)
    try {
      await onArchiveConversation(archivingSessionId)
      setArchivingSessionId('')
    } finally {
      setSessionActionBusy(false)
    }
  }

  return (
    <>
      <div className="workspace-context-toolbar">
        <label className="active-field-select">
          <MapPin size={16} />
          <span className="sr-only">Active field</span>
          <select
            aria-label="Active field"
            value={activeFieldContextId || (scenarioId ? `sample:${scenarioId}` : '')}
            disabled={!fieldsHydrated || savingField}
            onChange={event => {
              if (event.target.value.startsWith('sample:')) { onSelectScenario(event.target.value.slice(7)); return }
              const selected = storedFields.find(item => (item.field_context_id || item.id) === event.target.value)
              if (selected) onSelectStoredField(selected)
              else onStartNewField()
            }}
          >
            <option value="">General question · no field selected</option>
            {storedFields.map(item => (
              <option key={item.id} value={item.field_context_id || item.id}>{item.name}</option>
            ))}
            <optgroup label="Demonstration fields">
              {sampleProfiles.map(sample => (
                <option key={sample.id} value={`sample:${sample.id}`}>{sample.name} · example</option>
              ))}
            </optgroup>
          </select>
        </label>
        {questionSeason && activeFieldContextId ? <span className="question-season">{questionSeason} season</span> : null}
        {scenarioId ? <span className="example-badge">Demonstration data</span> : null}
        <div className="workspace-view-switch" role="group" aria-label="Workspace view">
          {(['chat', 'split', 'map'] as const).map(view => (
            <button
              key={view}
              type="button"
              className={`view-${view}`}
              aria-pressed={(workspaceView === 'split' && !wideWorkspace ? 'chat' : workspaceView) === view}
              onClick={() => setWorkspaceView(view)}
            >
              {view === 'chat' ? <MessageSquareText size={16} aria-hidden="true" /> : view === 'map' ? <MapIcon size={16} aria-hidden="true" /> : <Columns2 size={16} aria-hidden="true" />}
              {view === 'chat' ? 'Conversation' : view === 'map' ? 'Map' : 'Together'}
            </button>
          ))}
        </div>
      </div>

      <div className={`map-workspace analyze-workspace view-${workspaceView}`}>
        {mapMounted ? (
          <section
            id="map-panel"
            className="map-stage"
            aria-label="Map"
            hidden={!mapVisible}
            aria-hidden={!mapVisible || undefined}
          >
            <div className="map-toolbar">
              <div>
                <strong>{fieldName || 'Field map'}</strong>
                {mapSubtitle ? <span>{mapSubtitle}</span> : null}
              </div>
              <div className="map-actions" aria-label="Map tools">
                {committedWeatherPoint && networkMode === 'online' ? (
                  <details className="map-weather-pill" data-workspace-menu>
                    <summary aria-label="NASA POWER field weather" title="Recent NASA POWER gridded weather">
                      <CloudSun size={16} />
                      <span>NASA POWER</span>
                      {nasaPower.status === 'loading' ? (
                        <small>loading</small>
                      ) : nasaCoverage.hasData ? (
                        <small data-testid="map-nasa-power-summary">
                          {nasaPower.status === 'partial_available' ? `${nasaCoverage.observed}/${nasaCoverage.requested} days · ` : ''}
                          {powerMetricValue(nasaPower.payload?.parameter_summary?.PRECTOTCORR, 'sum')} mm · {powerMetricValue(nasaPower.payload?.parameter_summary?.WS2M, 'mean')} m/s
                        </small>
                      ) : (
                        <small>{nasaPower.status === 'idle' ? 'Check weather' : 'unavailable'}</small>
                      )}
                    </summary>
                    <section className="map-weather-popover" aria-label="NASA POWER recent field weather">
                      <div className="map-weather-heading">
                        <div>
                          <strong>Recent gridded weather</strong>
                          <span>{nasaCoverage.label}</span>
                        </div>
                        <button
                          type="button"
                          className="icon-button map-weather-refresh"
                          title="Refresh NASA POWER field weather"
                          aria-label="Refresh NASA POWER field weather"
                          disabled={nasaPower.status === 'loading'}
                          onClick={onRequestNasaPower}
                        >
                          <RefreshCw size={15} className={nasaPower.status === 'loading' ? 'spin' : ''} />
                        </button>
                      </div>
                      {nasaCoverage.hasData ? (
                        <>
                          <div className="map-weather-metrics">
                            <div><span>Mean air temp.</span><strong>{powerMetricValue(nasaPower.payload?.parameter_summary?.T2M, 'mean')} °C</strong>{nasaPower.payload?.parameter_summary?.T2M?.days !== undefined ? <small>{nasaPower.payload.parameter_summary.T2M.days} observed {nasaPower.payload.parameter_summary.T2M.days === 1 ? 'day' : 'days'}</small> : null}</div>
                            <div><span>Precipitation</span><strong>{powerMetricValue(nasaPower.payload?.parameter_summary?.PRECTOTCORR, 'sum')} mm</strong>{nasaPower.payload?.parameter_summary?.PRECTOTCORR?.days !== undefined ? <small>{nasaPower.payload.parameter_summary.PRECTOTCORR.days} observed {nasaPower.payload.parameter_summary.PRECTOTCORR.days === 1 ? 'day' : 'days'}</small> : null}</div>
                            <div><span>Mean wind</span><strong>{powerMetricValue(nasaPower.payload?.parameter_summary?.WS2M, 'mean')} m/s</strong>{nasaPower.payload?.parameter_summary?.WS2M?.days !== undefined ? <small>{nasaPower.payload.parameter_summary.WS2M.days} observed {nasaPower.payload.parameter_summary.WS2M.days === 1 ? 'day' : 'days'}</small> : null}</div>
                          </div>
                          <p>{nasaCoverage.observationLabel}{nasaPower.payload?.cache_hit ? ' · local cache' : ''}</p>
                          {requestedWeatherRange ? <p className="weather-request-window">Requested {requestedWeatherRange}</p> : null}
                          <p className={nasaPower.status === 'partial_available' ? 'weather-coverage-note' : undefined}>
                            {nasaPower.status === 'partial_available'
                              ? 'Partial window — totals reflect published gridded observations only.'
                              : 'Gridded satellite weather (NASA POWER).'}
                          </p>
                          {nasaPower.payload?.source ? (
                            <a href={nasaPower.payload.source} target="_blank" rel="noreferrer">Official NASA POWER response</a>
                          ) : null}
                        </>
                      ) : (
                        <p>{nasaPower.status === 'loading' ? 'Fetching recent gridded weather…' : nasaPower.message || 'Request recent weather using this field’s location.'}</p>
                      )}
                    </section>
                  </details>
                ) : null}
              </div>
            </div>
            <Suspense
              fallback={
                <div className="leaflet-map-shell">
                  <div className="leaflet-map map-loading" aria-label="Loading field map">
                    Loading map
                  </div>
                </div>
              }
            >
              <LeafletFieldMap
                key={isGeneralOverview ? 'general-overview' : 'field-map'}
                onLayerSelectionChange={onMapLayersChange}
                onManageDataPacks={onManageDataPacks}
                fieldKey={activeFieldContextId || scenarioId || 'general'}
                focusRequest={mapFocusRequest}
                allowNetwork={networkMode === 'online'}
                mode="inspect"
                scenarioId={scenarioId}
                fieldLabel={`${field.crop || 'Field'} ${field.region || field.jurisdiction}`}
                geometry={fieldGeometry}
                regionalCandidates={geoPriors?.candidate_regions || []}
                regionalFeatureCollection={geoPriors?.regional_feature_collection || null}
                onGeometryChange={noopGeometryChange}
                onStatusChange={onMapStatusChange}
              />
            </Suspense>
            <div className="map-context-bar" aria-label="Current field context">
              <div>
                <span aria-live="polite" className={isMapContextChecking || /failed|error|unavailable|invalid|cross|unsupported/i.test(boundaryStatus) ? undefined : 'sr-only'}>
                  {boundaryStatus}
                </span>
                <strong>
                  {fieldGeometry.kind === 'point'
                    ? 'Point location'
                    : fieldAcres !== null
                      ? `${fieldAcres.toLocaleString(undefined, { maximumFractionDigits: 1 })} ac · boundary estimate`
                      : fieldGeometry.kind === 'geojson'
                        ? 'Complete imported boundary'
                        : 'No location selected'}
                  {primaryGeoCandidate
                    ? ` · ${primaryGeoCandidate.system} ${primaryGeoCandidate.code}`
                    : ''}
                </strong>
              </div>
              <div className="map-context-actions">
                {fieldGeometry.kind === 'none' ? (
                  <button type="button" disabled={!fieldsHydrated || isAnalyzing} onClick={onOpenNewField}>
                    <Plus size={15} /> Add a field
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      className="map-insights-button"
                      disabled={!geometryReady}
                      title="Measure the boundary and explore mapped coverage"
                      onClick={onOpenMapInsights}
                    >
                      <Layers3 size={15} /> Field insights <ArrowUpRight size={13} />
                    </button>
                    <button type="button" onClick={onOpenFieldDetails}>
                      {hasSavedFieldDetails ? 'Open field details' : 'Browse saved fields'}
                    </button>
                  </>
                )}
              </div>
            </div>
          </section>
        ) : null}

        <aside id="chat-panel" className="chat-panel" aria-label="Agronomy chat">
          <div className="chat-heading">
            <h2>Conversation</h2>
            <button
              type="button"
              className="chat-reset-button"
              onClick={onResetChat}
              data-testid="reset-chat"
              title={fieldName ? 'Start a fresh chat for this field' : 'Start a fresh general chat'}
            >
              <Plus size={15} /> New chat
            </button>
          </div>
          <QuestionContextSummary
            key={activeFieldContextId || scenarioId || 'general'}
            kind={questionContextKind}
            crop={field.crop}
            region={field.region || field.jurisdiction}
            geometry={fieldGeometry}
            season={questionSeason}
            edited={questionContextEdited}
            requiresSave={questionContextRequiresSave}
            editingLocation={false}
            onOpenField={!mapVisible || questionContextRequiresSave ? onOpenFieldDetails : undefined}
          />
          <div className="conversation-controls">
            {renamingSessionId ? (
              <form className="conversation-rename-form" onSubmit={(event) => void submitRename(event)}>
                <label className="sr-only" htmlFor="rename-conversation-input">Conversation title</label>
                <input
                  id="rename-conversation-input"
                  aria-label="Conversation title"
                  value={renameDraft}
                  maxLength={120}
                  disabled={sessionActionBusy}
                  autoFocus
                  onChange={(event) => setRenameDraft(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Escape') setRenamingSessionId('')
                  }}
                />
                <button type="submit" disabled={sessionActionBusy || !renameDraft.trim()}>
                  {sessionActionBusy ? 'Saving…' : 'Save'}
                </button>
                <button type="button" disabled={sessionActionBusy} onClick={() => setRenamingSessionId('')}>
                  Cancel
                </button>
              </form>
            ) : archivingSessionId ? (
              <div className="conversation-archive-confirm" role="group" aria-label="Confirm archive conversation">
                <span>Archive this conversation?</span>
                <button
                  type="button"
                  className="archive-confirm-danger"
                  disabled={sessionActionBusy}
                  onClick={() => void confirmArchive()}
                >
                  {sessionActionBusy ? 'Archiving…' : 'Archive'}
                </button>
                <button type="button" disabled={sessionActionBusy} onClick={() => setArchivingSessionId('')}>
                  Cancel
                </button>
              </div>
            ) : (
              <>
                <label htmlFor="saved-conversation">Saved conversations</label>
                <select
                  id="saved-conversation"
                  aria-label="Saved conversations"
                  value={activeSavedSession ? sessionId : ''}
                  onChange={(event) => onOpenSavedConversation(event.target.value)}
                >
                  <option value="" disabled>{sessionId ? 'Select a saved chat' : 'New chat · unsaved until asked'}</option>
                  <optgroup label="General">
                    {generalConversations.map(item => (
                      <option key={item.session_id} value={item.session_id}>{generalConversationLabels.get(item.session_id)}</option>
                    ))}
                  </optgroup>
                  {conversationBaseKey !== 'general' ? (
                    <optgroup label={activeFieldContextId ? `Current field · ${fieldName}` : `Example field · ${fieldName}`}>
                      {fieldConversations.map(item => (
                        <option key={item.session_id} value={item.session_id}>{fieldConversationLabels.get(item.session_id)}</option>
                      ))}
                    </optgroup>
                  ) : null}
                </select>
                {activeSavedSession ? (
                  <div className="conversation-session-actions">
                    <button
                      type="button"
                      aria-label="Rename conversation"
                      title="Rename conversation"
                      disabled={isAnalyzing || sessionActionBusy}
                      onClick={() => {
                        setArchivingSessionId('')
                        setRenameDraft(cleanSessionTitle(activeSavedSession.title, fieldName || 'Chat'))
                        setRenamingSessionId(activeSavedSession.session_id)
                      }}
                    >
                      <Pencil size={13} aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      aria-label="Archive conversation"
                      title="Archive conversation"
                      disabled={isAnalyzing || sessionActionBusy}
                      onClick={() => {
                        setRenamingSessionId('')
                        setArchivingSessionId(activeSavedSession.session_id)
                      }}
                    >
                      <Archive size={13} aria-hidden="true" />
                    </button>
                  </div>
                ) : null}
              </>
            )}
          </div>

          {offlineStorageRepair ? (
            <div className="demo-alert" role="alert" data-testid="offline-storage-recovery-notice">
              <strong>Unreadable local data was preserved</strong>
              <p>
                The application did not load the affected {offlineStorageRepair.store.replace(/_/g, ' ')} data.
                Download the private recovery file before clearing browser storage.
              </p>
              <div className="recovery-actions">
                <button type="button" onClick={() => downloadPhase6OfflineStorageRecovery(offlineStorageRepair)}>
                  Download recovery file
                </button>
                <button type="button" onClick={onDismissStorageRepair}>
                  Dismiss
                </button>
              </div>
            </div>
          ) : null}

          <div className={`network-answer-state ${answerCapability.state}${runtimeHealthy ? ' compact' : ''}`}>
            <span className="sr-only">Next question readiness</span>
            {!runtimeHealthy ? (
              <strong>
                {answerCapability.canGenerateAnswer && !selectedModelReady
                  ? 'Local service connected'
                  : answerCapability.state === 'runtime_online'
                    ? 'Local answers available'
                    : answerCapability.state === 'runtime_offline'
                      ? networkMode === 'unknown' ? 'Local runtime · source mode unknown' : 'Offline answers available'
                      : answerCapability.state === 'notes_only'
                        ? 'Notes only · runtime unavailable'
                        : 'Checking answer engine…'}
              </strong>
            ) : null}
            <details className="answer-runtime-disclosure">
              <summary>Runtime &amp; request details</summary>
              {answerCapability.state !== 'notes_only' ? <p>{answerCapability.detail}</p> : null}
              {latestTurn ? <ConversationRuntimeStatus turn={latestTurn} /> : <p>No answer request yet.</p>}
              {!selectedModelReady && currentReadiness?.requires_model !== false && selectedModelProfile?.local_detail ? (
                <p>{selectedModelProfile.local_detail}</p>
              ) : null}
            </details>
            {answerCapability.state === 'notes_only' ? <span>{answerCapability.detail}</span> : null}
            {showModelReadinessNotice ? (
              <div className="model-setup-notice" role="status">
                <strong>
                  {!message.trim()
                    ? 'Model optional for calculations'
                    : checkingTurnReadiness
                      ? 'Checking calculation support'
                      : currentReadiness?.requires_model === false
                        ? currentReadiness.status === 'clarification_required'
                          ? 'Calculation input needed'
                          : 'Calculation ready'
                        : 'Model setup required'}
                </strong>
                <p>
                  {!message.trim()
                    ? 'Enter a question to check local calculation support, or install a model for generated answers.'
                    : currentReadiness?.requires_model === false
                      ? currentReadiness.calculator?.clarification || 'This supplied-input calculation can run locally without the model.'
                      : currentReadiness?.status === 'unknown'
                        ? 'This calculation is planned, but its complete-input readiness has not been verified. Model setup is still required before submitting it.'
                        : checkingTurnReadiness
                          ? 'Checking whether this question can use a local calculation.'
                          : 'Download or select a model in Model settings.'}
                </p>
              </div>
            ) : null}
            {runtimeAccess === 'unavailable' ? (
              <button type="button" onClick={onRecoverRuntime}>Retry local runtime</button>
            ) : null}
          </div>

          {loadingConversation ? <p role="status" className="conversation-loading">Loading saved conversation…</p> : null}
          <div
            ref={conversationThreadRef}
            className="conversation-thread"
            aria-label="Conversation"
            onScroll={event => {
              const el = event.currentTarget
              followConversationRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100
            }}
          >
            {turns.length > visibleTurnCount ? (
              <button className="text-button" type="button" onClick={onShowMoreTurns}>Show earlier messages</button>
            ) : null}
            {turns.length === 0 && !isAnalyzing && !loadingConversation ? (
              <div className="conversation-empty">
                <div className="question-starters">
                  {[
                    { label: 'Plan a soil sample', question: 'What should a useful soil sample record include?' },
                    { label: 'Convert units', question: 'Convert 100 lb/ac to kg/ha.' },
                    { label: 'Compare two areas', question: 'How do I compare a weak patch with a healthy area?' },
                  ].map(({ label, question }) => (
                    <button
                      type="button"
                      key={label}
                      onClick={() => { setMessage(question); questionInputRef.current?.focus() }}
                    >
                      {label}<ArrowUpRight size={16} />
                    </button>
                  ))}
                  {!fieldName ? (
                    <button type="button" onClick={() => onSelectScenario(sampleProfiles[0].id)}>
                      Explore an example field<ArrowUpRight size={16} />
                    </button>
                  ) : null}
                </div>
              </div>
            ) : null}
            {turns.slice(-visibleTurnCount).map((turn) => (
              <Fragment key={turn.turn_id}>
                <article className="chat-message user-message">
                  <span>You</span>
                  <p>{turn.user_message}</p>
                </article>
                <article
                  ref={turn.turn_id === latestTurn?.turn_id ? latestAssistantMessageRef : undefined}
                  className="chat-message assistant-message"
                >
                  <span>Open Agronomy Agent</span>
                  {retainedDraftHitTokenLimit(turn) ? (
                    <p className="answer-limit-note">The model reached its token limit. This answer may be incomplete.</p>
                  ) : null}
                  <FormattedAnswer text={turn.answer} />
                  <div className="answer-footer">
                    <AnswerOriginLabel turn={turn} />
                    <AnswerContextDisclosure
                      receipt={turn.trace?.metadata?.field_context_compiler as Record<string, unknown> | undefined}
                      onReviewEvidence={() => onOpenEvidence(turn.turn_id)}
                    />
                    <button
                      type="button"
                      className="answer-source-button"
                      onClick={() => onOpenEvidence(turn.turn_id)}
                    >
                      <BookOpen size={14} /> Sources &amp; checks <ArrowUpRight size={13} />
                    </button>
                  </div>
                </article>
              </Fragment>
            ))}
            {isAnalyzing ? (
              <>
                <article className="chat-message user-message pending-message">
                  <span>You</span>
                  <p>{pendingQuestion}</p>
                </article>
                <article className="chat-message assistant-message working-message">
                  <span>Open Agronomy Agent</span>
                  <p className={streamProgress.length ? 'sr-only' : undefined} aria-label="Answer execution and origin">Preparing answer…</p>
                  <StreamProgressPanel steps={streamProgress} draft={streamDraft} />
                  {streamDraft ? <FormattedAnswer text={streamDraft} /> : null}
                </article>
              </>
            ) : null}
          </div>

          <form className="chat-composer" onSubmit={onSendQuestion}>
            <label className="composer-label" htmlFor="agronomy-question">Your question</label>
            <textarea
              id="agronomy-question"
              ref={questionInputRef}
              value={message}
              onChange={(event) => setMessage(event.target.value)}
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  if (canSubmit) event.currentTarget.form?.requestSubmit()
                }
              }}
              disabled={isAnalyzing}
              placeholder={fieldName ? 'Describe an observation or ask about this field…' : 'What would you like to understand?'}
              rows={2}
            />
            {selectedImagery ? (
              <div className="composer-actions">
                <span>Satellite analysis attached</span>
                <button type="button" className="composer-reference" disabled={isAnalyzing} onClick={onRemoveImagery}>
                  Remove analysis
                </button>
              </div>
            ) : null}
            <div className="composer-actions">
              <button type="button" className="composer-reference" onClick={onOpenSources}>
                <Upload size={16} /> Add reference{privateKnowledgeCount ? ` (${privateKnowledgeCount})` : ''}
              </button>
              {sessionId ? (
                <button type="button" className="icon-button" aria-label="Refresh conversation" disabled={isAnalyzing} onClick={onRefreshConversation}>
                  <RefreshCw size={15} />
                </button>
              ) : null}
              <ModelSettings
                profiles={modelProfiles}
                modelId={modelId}
                onSelect={onSelectModel}
                onProfilesChange={onModelProfilesChange}
                runtimeAccess={runtimeAccess}
                busy={isAnalyzing}
                mobile={!wideWorkspace}
                viewKey={`analyze:${workspaceView}:${activeFieldContextId}`}
              />
              <button type="submit" disabled={!canSubmit}>
                <Send size={17} /> {isAnalyzing ? 'Working' : 'Ask'}
              </button>
            </div>
          </form>
        </aside>
      </div>
    </>
  )
}
