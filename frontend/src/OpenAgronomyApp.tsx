import { Suspense, useEffect, useRef, useState } from 'react'
import { Plus } from 'lucide-react'
import { apiGet } from './api'
import { rememberConversation } from './conversationSelection'
import type { Farm } from './farmTypes'
import { useFieldWorkspaceState } from './hooks/useFieldWorkspaceState'
import { useRuntimeSession, type RecoverySnapshot } from './hooks/useRuntimeSession'
import { useTurnSubmission } from './hooks/useTurnSubmission'
import { savePhase6ChatDraft } from './offlineDrafts'
import {
  PHASE6_OFFLINE_STORAGE_REPAIRED_EVENT,
  type Phase6OfflineStorageRepairDetail,
} from './offlineStorageRepair'
import type { PrivateKnowledgeInspection } from './PrivateKnowledgePanel'
import { QuestionsWorkspace } from './QuestionsWorkspace'
import { buildReviewerExportMarkdown, reviewerExportFilename } from './reviewerExport'
import {
  buildSourceCheckSummary,
  buildTraceToolGroups,
  mapContextEvidenceCards,
} from './sourceCards'
import { useWorkspaceMenus } from './useWorkspaceMenus'
import { WorkspaceDialog } from './WorkspaceDialog'
import { WorkspaceNavigation, type WorkspacePage as Page } from './WorkspaceNavigation'
import { recoverableLazy as lazy, WorkspaceSectionBoundary } from './WorkspaceSectionBoundary'
import './FieldRecords.css'
import {
  conversationLabels,
  copyTextToClipboard,
  currentHashPage,
  fallbackAdapterReadiness,
  fieldGeometryToGeoJson,
  freshConversationKey,
  geometrySummary,
  pageHash,
  publicToolCards,
  sessionContextValue,
  storedFieldConversationKey,
  topDocs,
  type DemoMode,
  type PublicAdapterReadiness,
} from './agronomyAppTypes'

export { AnswerContextDisclosure, answerModelLineageView, FormattedAnswer } from './AnswerRendering'

const FarmWorkspace = lazy(() => import('./FarmWorkspace'), 'Farm workspace')
const FieldMapInsights = lazy(() => import('./FieldMapInsights').then(module => ({ default: module.FieldMapInsights })), 'Field insights')
const FieldSetupDialog = lazy(() => import('./FieldSetupDialog').then(module => ({ default: module.FieldSetupDialog })), 'Field setup')
const EvidencePage = lazy(() => import('./EvidencePage'), 'Evidence')
const SourcesPage = lazy(() => import('./SourcesPage'), 'Data management')
const OpenAgronomyInfoPages = lazy(() => import('./OpenAgronomyInfoPages'), 'Information page')

export function OpenAgronomyApp() {
  const [page, setPage] = useState<Page>(() => currentHashPage())
  const [mode] = useState<DemoMode>('agronomic_rag')
  const [error, setError] = useState('')
  const [status, setStatus] = useState('Ready')
  const [isAnalyzing, setIsAnalyzing] = useState(false)
  const [privateKnowledge, setPrivateKnowledge] = useState<PrivateKnowledgeInspection[]>([])
  const [adapterReadiness, setAdapterReadiness] = useState<PublicAdapterReadiness>(fallbackAdapterReadiness)
  const [offlineStorageRepair, setOfflineStorageRepair] = useState<Phase6OfflineStorageRepairDetail | null>(null)
  const [mapInsightsOpen, setMapInsightsOpen] = useState(false)
  const [mapAnalysisLayers, setMapAnalysisLayers] = useState<string[]>([])
  const [evidenceOpen, setEvidenceOpen] = useState(false)
  const [setupFarms, setSetupFarms] = useState<Farm[] | undefined>(undefined)
  const [workspaceView, setWorkspaceView] = useState<'chat' | 'split' | 'map'>('split')
  const [wideWorkspace, setWideWorkspace] = useState(() =>
    typeof window.matchMedia === 'function' && window.matchMedia('(min-width: 1051px)').matches,
  )

  const conversationThreadRef = useRef<HTMLDivElement | null>(null)
  const latestAssistantMessageRef = useRef<HTMLElement | null>(null)
  const questionInputRef = useRef<HTMLTextAreaElement | null>(null)
  const observedTurnCountRef = useRef(0)
  const completedTurnPendingRef = useRef(false)
  const followConversationRef = useRef(true)

  const activeFieldRef = useRef('')
  const activeConversationKeyRef = useRef('')
  const leaveSubmissionViewRef = useRef<() => void>(() => undefined)
  const setMessageRef = useRef<(text: string) => void>(() => undefined)

  const navigateToPage = (nextPage: Page, scope?: URLSearchParams) => {
    setPage(nextPage)
    if (typeof window === 'undefined') return
    const nextHash = scope ? `${pageHash(nextPage)}?${scope}` : pageHash(nextPage)
    if (window.location.hash !== nextHash) {
      const oldURL = window.location.href
      window.history.pushState(null, '', nextHash)
      window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL: window.location.href }))
    }
  }

  useEffect(() => {
    if (typeof window === 'undefined') return
    const showRecoveryNotice = (event: Event) => {
      setOfflineStorageRepair((event as CustomEvent<Phase6OfflineStorageRepairDetail>).detail)
    }
    window.addEventListener(PHASE6_OFFLINE_STORAGE_REPAIRED_EVENT, showRecoveryNotice)
    return () => window.removeEventListener(PHASE6_OFFLINE_STORAGE_REPAIRED_EVENT, showRecoveryNotice)
  }, [])

  const runtime = useRuntimeSession({
    activeFieldRef,
    activeConversationKeyRef,
    setError,
  })

  const fieldState = useFieldWorkspaceState({
    networkMode: runtime.networkMode,
    sessions: runtime.sessions,
    isAnalyzing,
    activeFieldRef,
    activeConversationKeyRef,
    setSessionId: runtime.setSessionId,
    setTurns: runtime.setTurns,
    setEvidenceTurnId: runtime.setEvidenceTurnId,
    setMessage: (text) => setMessageRef.current(text),
    setStatus,
    setError,
    leaveSubmissionView: () => leaveSubmissionViewRef.current(),
    onFieldCreatedNavigate: (hash) => {
      navigateToPage('farms')
      window.history.replaceState(null, '', hash)
      window.dispatchEvent(new HashChangeEvent('hashchange'))
      setWorkspaceView('split')
    },
  })

  activeFieldRef.current = fieldState.activeFieldContextId
  activeConversationKeyRef.current = fieldState.activeFieldConversationKey

  const recoveryViewRef = useRef<RecoverySnapshot>({
    fieldId: fieldState.activeFieldContextId,
    conversationKey: fieldState.activeFieldConversationKey,
    sessionId: runtime.sessionId,
    turns: runtime.turns,
    isAnalyzing,
    savingField: fieldState.savingField,
    revision: 0,
  })
  const recoveryView = recoveryViewRef.current
  if (recoveryView.fieldId !== fieldState.activeFieldContextId
    || recoveryView.conversationKey !== fieldState.activeFieldConversationKey
    || recoveryView.sessionId !== runtime.sessionId
    || recoveryView.turns !== runtime.turns
    || recoveryView.isAnalyzing !== isAnalyzing
    || recoveryView.savingField !== fieldState.savingField) {
    recoveryViewRef.current = {
      fieldId: fieldState.activeFieldContextId,
      conversationKey: fieldState.activeFieldConversationKey,
      sessionId: runtime.sessionId,
      turns: runtime.turns,
      isAnalyzing,
      savingField: fieldState.savingField,
      revision: recoveryView.revision + 1,
    }
  }

  const submission = useTurnSubmission({
    mode,
    modelId: runtime.modelId,
    selectedModelProfile: runtime.selectedModelProfile,
    selectedModelReady: runtime.selectedModelReady,
    ragConfig: runtime.ragConfig,
    answerCapability: runtime.answerCapability,
    fieldsHydrated: fieldState.fieldsHydrated,
    savingField: fieldState.savingField,
    loadingConversation: runtime.loadingConversation,
    questionContextRequiresSave: fieldState.questionContextRequiresSave,
    readinessContextRevision: fieldState.readinessContextRevision,
    field: fieldState.field,
    fieldName: fieldState.fieldName,
    scenarioId: fieldState.scenarioId,
    activeScenario: fieldState.activeScenario,
    fieldGeometry: fieldState.fieldGeometry,
    primaryGeoCandidate: fieldState.primaryGeoCandidate,
    officialIntersections: fieldState.officialIntersections,
    officialLayerStatus: fieldState.officialLayerStatus,
    privateKnowledge,
    activeFieldContextId: fieldState.activeFieldContextId,
    activeFieldConversationKey: fieldState.activeFieldConversationKey,
    setActiveFieldConversationKey: fieldState.setActiveFieldConversationKey,
    activeFieldRecordUpdatedAt: fieldState.activeFieldRecordUpdatedAt,
    chosenQuestionSeason: fieldState.chosenQuestionSeason,
    setQuestionSeason: fieldState.setQuestionSeason,
    activeFieldRef: fieldState.activeFieldRef,
    activeConversationKeyRef: fieldState.activeConversationKeyRef,
    activeFieldRecordUpdatedAtRef: fieldState.activeFieldRecordUpdatedAtRef,
    sessions: runtime.sessions,
    setSessions: runtime.setSessions,
    sessionId: runtime.sessionId,
    setSessionId: runtime.setSessionId,
    activeSessionRef: runtime.activeSessionRef,
    turns: runtime.turns,
    setTurns: runtime.setTurns,
    setEvidenceTurnId: runtime.setEvidenceTurnId,
    setRuntimeAccess: runtime.setRuntimeAccess,
    setError,
    ensureSession: runtime.ensureSession,
    retrieveConversation: runtime.retrieveConversation,
    recoveryViewRef,
    followConversationRef,
    onStartNewField: fieldState.startNewField,
    onNavigateAnalyze: () => navigateToPage('analyze'),
    onTurnCompleted: () => fieldState.setReadinessContextRevision((rev) => rev + 1),
    isAnalyzing,
    setIsAnalyzing,
    status,
    setStatus,
  })

  leaveSubmissionViewRef.current = submission.leaveSubmissionView
  setMessageRef.current = submission.setMessage

  useWorkspaceMenus(`${page}:${workspaceView}:${fieldState.activeFieldContextId}`)

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const media = window.matchMedia('(min-width: 1051px)')
    const update = () => setWideWorkspace(media.matches)
    media.addEventListener?.('change', update)
    return () => media.removeEventListener?.('change', update)
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const syncPageFromHash = () => setPage(currentHashPage())
    window.addEventListener('hashchange', syncPageFromHash)
    window.addEventListener('popstate', syncPageFromHash)
    syncPageFromHash()
    return () => {
      window.removeEventListener('hashchange', syncPageFromHash)
      window.removeEventListener('popstate', syncPageFromHash)
    }
  }, [])

  const triggerRuntimeRecovery = () => void runtime.recoverRuntime({
    recoveryViewRef,
    scenarioId: fieldState.scenarioId,
    savingField: fieldState.savingField,
    loadActiveStoredFieldId: fieldState.loadActiveStoredFieldId,
    onRestoreField: (restored) => {
      fieldState.loadStoredField(restored)
      fieldState.setStoredFieldRestoreAttempted(true)
    },
    onFieldsRecovered: fieldState.applyRecoveredFields,
  })
  const triggerRuntimeRecoveryRef = useRef(triggerRuntimeRecovery)
  triggerRuntimeRecoveryRef.current = triggerRuntimeRecovery

  useEffect(() => {
    if (typeof window === 'undefined') return
    const checkRuntime = () => {
      if (runtime.runtimeAccess === 'unavailable') triggerRuntimeRecoveryRef.current()
    }
    window.addEventListener('offline', runtime.markRuntimeUnavailable)
    window.addEventListener('online', checkRuntime)
    return () => {
      window.removeEventListener('offline', runtime.markRuntimeUnavailable)
      window.removeEventListener('online', checkRuntime)
    }
  }, [runtime.runtimeAccess, runtime.markRuntimeUnavailable])

  useEffect(() => {
    if (!fieldState.newFieldOpen || fieldState.fieldStorageMode !== 'account_workspace') {
      setSetupFarms(undefined)
      return
    }
    let active = true
    apiGet<{ farms: Farm[] }>('/api/farms')
      .then((result) => {
        if (active && Array.isArray(result.farms)) setSetupFarms(result.farms)
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [fieldState.newFieldOpen, fieldState.fieldStorageMode])

  useEffect(() => {
    if (page !== 'evidence' && !evidenceOpen) return
    let active = true
    ;(async () => {
      try {
        const readiness = await apiGet<PublicAdapterReadiness>('/api/tools/public-adapter-readiness')
        if (active) setAdapterReadiness(readiness)
      } catch {
        if (active) setAdapterReadiness(fallbackAdapterReadiness)
      }
    })()
    return () => { active = false }
  }, [page, evidenceOpen])

  useEffect(() => {
    const conversation = conversationThreadRef.current
    if (!conversation) return
    if (runtime.turns.length > observedTurnCountRef.current) completedTurnPendingRef.current = true
    observedTurnCountRef.current = runtime.turns.length
    const frame = window.requestAnimationFrame(() => {
      if (conversationThreadRef.current !== conversation) return
      if (isAnalyzing && followConversationRef.current) {
        conversation.scrollTop = conversation.scrollHeight
        return
      }
      const latestAnswer = latestAssistantMessageRef.current
      if (!completedTurnPendingRef.current || !latestAnswer) return
      const conversationTop = conversation.getBoundingClientRect().top
      const answerTop = latestAnswer.getBoundingClientRect().top
      conversation.scrollTop = Math.max(0, conversation.scrollTop + answerTop - conversationTop - 8)
      completedTurnPendingRef.current = false
    })
    return () => window.cancelAnimationFrame(frame)
  }, [page, workspaceView, runtime.turns.length, isAnalyzing, submission.streamDraft, submission.streamProgress.length])

  const latestTurn = runtime.turns[runtime.turns.length - 1] || null
  const evidenceTurn = runtime.turns.find((turn) => turn.turn_id === runtime.evidenceTurnId) || latestTurn
  const evidenceDocs = topDocs(evidenceTurn)
  const evidenceRetrievedDocCount = evidenceTurn?.trace?.retrieved_docs?.length || 0
  const evidenceLiveToolCards = publicToolCards(evidenceTurn)
  const evidenceMapCards = mapContextEvidenceCards(evidenceTurn)
  const evidenceSourceSummary = buildSourceCheckSummary(evidenceLiveToolCards, evidenceMapCards)
  const evidenceTraceGroups = buildTraceToolGroups(evidenceTurn, evidenceMapCards)

  const scopedSessions = (scope: string) => runtime.sessions.filter((session) => {
    const key = sessionContextValue(session, 'field_conversation_key')
    const boundFieldId = sessionContextValue(session, 'field_context_id')
    return !session.archived && session.status !== 'archived'
      && (key === scope || key.startsWith(`${scope}:chat:`))
      && (scope === 'general' ? !boundFieldId : !fieldState.activeFieldContextId || !boundFieldId || boundFieldId === fieldState.activeFieldContextId)
  })
  const generalConversations = scopedSessions('general')
  const fieldConversations = submission.conversationBaseKey === 'general' ? [] : scopedSessions(submission.conversationBaseKey)
  const generalConversationLabels = conversationLabels(generalConversations, 'General chat')
  const fieldConversationLabels = conversationLabels(fieldConversations, 'Field chat')

  const openActiveFieldDetails = () => {
    if (!fieldState.hasSavedFieldDetails) {
      navigateToPage('farms')
      return
    }
    const scope = new URLSearchParams()
    scope.set('field', fieldState.activeFieldContextId)
    if (submission.questionSeason) scope.set('season', String(submission.questionSeason))
    navigateToPage('farms', scope)
  }

  const reviewerExportMarkdown = (generatedAt: string): string | null => {
    if (!evidenceTurn) return null
    return buildReviewerExportMarkdown({
      generatedAt,
      field: {
        crop: fieldState.field.crop,
        region: fieldState.field.region,
        jurisdiction: fieldState.field.jurisdiction,
        acres: fieldState.activeArea,
        concern: fieldState.field.concern,
        notes: fieldState.field.notes,
        geometrySummary: geometrySummary(fieldState.fieldGeometry),
        regionalContext: fieldState.officialIntersections.map(
          (item) => `${item.system} ${item.code}: ${item.name} (${Math.round(item.coverage_estimate * 100)}% field coverage estimate)`,
        ),
        sourceBoundary: fieldState.fieldGeometry.kind === 'none'
          ? 'No location or boundary supplied; regional map context is unavailable.'
          : fieldState.geoPriors?.disclaimer || 'Map and public-source context are decision-support priors, not field truth.',
      },
      turn: evidenceTurn,
      docs: evidenceDocs,
      graphHits: evidenceTurn.trace?.graph_hits || [],
      publicTools: evidenceLiveToolCards,
      mapEvidenceCards: evidenceMapCards,
    })
  }

  const copyReviewerReport = async () => {
    const generatedAt = new Date().toISOString()
    const report = reviewerExportMarkdown(generatedAt)
    if (!report) {
      setStatus('Ask a question before exporting a review report.')
      return
    }
    try {
      await copyTextToClipboard(report)
      setStatus('Reviewer report copied to clipboard')
    } catch (err) {
      setStatus('Copy failed')
      setError(String((err as Error).message || err))
    }
  }

  const downloadReviewerReport = () => {
    const generatedAt = new Date().toISOString()
    const report = reviewerExportMarkdown(generatedAt)
    if (!report || !evidenceTurn) {
      setStatus('Ask a question before exporting a review report.')
      return
    }
    const blob = new Blob([report], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = reviewerExportFilename(evidenceTurn, generatedAt)
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
    setStatus('Reviewer report downloaded')
  }

  const evidenceProps = {
    latestTurn: evidenceTurn,
    docs: evidenceDocs,
    liveToolCards: evidenceLiveToolCards,
    mapEvidenceCards: evidenceMapCards,
    retrievedDocCount: evidenceRetrievedDocCount,
    sourceCheckSummary: evidenceSourceSummary,
    traceToolGroups: evidenceTraceGroups,
    adapterReadiness,
    onCopyReport: () => void copyReviewerReport(),
    onDownloadReport: downloadReviewerReport,
  }

  return (
    <main className="demo-app workspace-shell" data-page={page}>
      <WorkspaceNavigation
        page={page}
        onNavigate={navigateToPage}
        answerCapability={runtime.answerCapability}
        mobile={!wideWorkspace}
      />
      <div className="workspace-content">
        {page !== 'farms' && page !== 'records' ? (
          <header className="workspace-topbar">
            <div>
              <h1>
                {page === 'analyze'
                  ? (fieldState.fieldName ? `Questions · ${fieldState.fieldName}` : 'Questions')
                  : page === 'sources'
                    ? 'Data management'
                    : page === 'evidence'
                      ? 'Behind the answer'
                      : page === 'privacy'
                        ? 'Privacy & data'
                        : 'About Open Agronomy'}
              </h1>
            </div>
            {page === 'analyze' ? (
              <div className="farm-actions">
                <button
                  className="primary-button"
                  type="button"
                  onClick={() => { fieldState.setNewFieldFarmId(null); fieldState.setNewFieldOpen(true) }}
                  disabled={!fieldState.fieldsHydrated || fieldState.savingField}
                >
                  <Plus size={17} /> Add field
                </button>
              </div>
            ) : null}
          </header>
        ) : null}

        {error ? <div className="demo-alert" role="alert">{error}</div> : null}

        <WorkspaceSectionBoundary key={page} label="This page">
          {page === 'farms' || page === 'records' ? (
            <Suspense fallback={<p role="status">Opening farm workspace…</p>}>
              <FarmWorkspace
                mode={page}
                allowNetwork={runtime.networkMode === 'online'}
                refreshKey={fieldState.storedFields.map(item => `${item.id}:${item.updatedAt || ''}`).join('|')}
                onFieldsImported={() => void fieldState.refreshStoredFields()}
                onFieldsChanged={() => void fieldState.refreshStoredFields()}
                onAddField={farmId => { fieldState.setNewFieldFarmId(farmId); fieldState.setNewFieldOpen(true) }}
                onGeneralQuestion={() => { fieldState.startNewField(); fieldState.setQuestionSeason(null); navigateToPage('analyze') }}
                onAsk={(id, question, season, imageryJobId) => {
                  const selected = fieldState.storedFields.find(item => (item.field_context_id || item.id) === id)
                  if (!selected) {
                    setError('Reload the workspace to load this field before asking.')
                    return
                  }
                  fieldState.loadStoredField(selected)
                  fieldState.setQuestionSeason(season ?? null)
                  const fieldKey = storedFieldConversationKey(id)
                  const key = freshConversationKey(fieldKey)
                  if (question) savePhase6ChatDraft(key, question, { imagery: imageryJobId ? { jobId: imageryJobId, season } : undefined })
                  rememberConversation(fieldKey, key)
                  fieldState.setActiveFieldConversationKey(key)
                  runtime.setSessionId('')
                  runtime.setTurns([])
                  navigateToPage('analyze')
                  setWorkspaceView('chat')
                }}
              />
            </Suspense>
          ) : null}

          {page === 'analyze' ? (
            <QuestionsWorkspace
              workspaceView={workspaceView}
              setWorkspaceView={setWorkspaceView}
              wideWorkspace={wideWorkspace}
              fieldsHydrated={fieldState.fieldsHydrated}
              savingField={fieldState.savingField}
              isAnalyzing={isAnalyzing}
              loadingConversation={runtime.loadingConversation}
              networkMode={runtime.networkMode}
              runtimeAccess={runtime.runtimeAccess}
              answerCapability={runtime.answerCapability}
              storedFields={fieldState.storedFields}
              activeFieldContextId={fieldState.activeFieldContextId}
              scenarioId={fieldState.scenarioId}
              fieldName={fieldState.fieldName}
              field={fieldState.field}
              questionSeason={submission.questionSeason}
              hasSavedFieldDetails={fieldState.hasSavedFieldDetails}
              mapGeometry={fieldState.mapGeometry}
              isPickingTempPoint={fieldState.isPickingTempPoint}
              tempPointDraft={fieldState.tempPointDraft}
              geometryReady={fieldState.geometryReady}
              isMapContextChecking={fieldState.isMapContextChecking}
              boundaryStatus={fieldState.boundaryStatus}
              geoPriors={fieldState.geoPriors}
              primaryGeoCandidate={fieldState.primaryGeoCandidate}
              committedWeatherPoint={fieldState.committedWeatherPoint}
              nasaPower={fieldState.nasaPower}
              onRequestNasaPower={() => void fieldState.requestNasaPower()}
              onSelectStoredField={fieldState.loadStoredField}
              onSelectScenario={fieldState.applyScenario}
              onStartNewField={fieldState.startNewField}
              onOpenNewField={() => fieldState.setNewFieldOpen(true)}
              onOpenFieldDetails={openActiveFieldDetails}
              onOpenMapInsights={() => setMapInsightsOpen(true)}
              onMapLayersChange={setMapAnalysisLayers}
              onBeginTemporaryPoint={() => { setWorkspaceView('map'); fieldState.beginTemporaryPoint() }}
              onTemporaryPointChange={fieldState.onTemporaryPointChange}
              onCancelTemporaryPoint={fieldState.cancelTemporaryPoint}
              onApplyTemporaryPoint={() => void fieldState.applyTemporaryPoint()}
              onMapStatusChange={fieldState.setBoundaryStatus}
              questionContextKind={fieldState.questionContextKind}
              questionContextEdited={fieldState.questionContextEdited}
              questionContextRequiresSave={fieldState.questionContextRequiresSave}
              fieldGeometry={fieldState.fieldGeometry}
              sessions={runtime.sessions}
              sessionId={runtime.sessionId}
              generalConversations={generalConversations}
              fieldConversations={fieldConversations}
              generalConversationLabels={generalConversationLabels}
              fieldConversationLabels={fieldConversationLabels}
              conversationBaseKey={submission.conversationBaseKey}
              onOpenSavedConversation={submission.openSavedConversation}
              onResetChat={submission.resetChat}
              onRefreshConversation={() => void runtime.refreshConversation(isAnalyzing)}
              onRecoverRuntime={triggerRuntimeRecovery}
              latestTurn={latestTurn}
              turns={runtime.turns}
              visibleTurnCount={submission.visibleTurnCount}
              onShowMoreTurns={() => submission.setVisibleTurnCount(count => count + 20)}
              pendingQuestion={submission.pendingQuestion}
              streamProgress={submission.streamProgress}
              streamDraft={submission.streamDraft}
              selectedModelReady={runtime.selectedModelReady}
              selectedModelProfile={runtime.selectedModelProfile}
              currentReadiness={submission.currentReadiness}
              checkingTurnReadiness={submission.checkingTurnReadiness}
              showModelReadinessNotice={submission.showModelReadinessNotice}
              questionModelReady={submission.questionModelReady}
              offlineStorageRepair={offlineStorageRepair}
              onDismissStorageRepair={() => setOfflineStorageRepair(null)}
              message={submission.message}
              setMessage={submission.setMessage}
              selectedImagery={submission.selectedImagery}
              onRemoveImagery={() => submission.setDraftImagery(undefined)}
              privateKnowledgeCount={privateKnowledge.length}
              onOpenSources={() => navigateToPage('sources')}
              modelProfiles={runtime.modelProfiles}
              modelId={runtime.modelId}
              onSelectModel={runtime.setModelId}
              onModelProfilesChange={runtime.setModelProfiles}
              onSendQuestion={(event) => void submission.sendQuestion(event)}
              onOpenEvidence={(turnId) => { runtime.setEvidenceTurnId(turnId); setEvidenceOpen(true) }}
              conversationThreadRef={conversationThreadRef}
              latestAssistantMessageRef={latestAssistantMessageRef}
              questionInputRef={questionInputRef}
              followConversationRef={followConversationRef}
            />
          ) : null}

          {page === 'evidence' ? (
            <Suspense fallback={<p role="status">Opening evidence…</p>}>
              <EvidencePage {...evidenceProps} />
            </Suspense>
          ) : null}

          {page === 'sources' ? (
            <Suspense fallback={<p role="status">Opening data management…</p>}>
              <SourcesPage
                privateKnowledge={privateKnowledge}
                onPrivateKnowledgeAdded={(inspection) =>
                  setPrivateKnowledge((current) => [
                    inspection,
                    ...current.filter((item) => item.raw_sha256 !== inspection.raw_sha256),
                  ])
                }
                onClearPrivateKnowledge={() => setPrivateKnowledge([])}
              />
            </Suspense>
          ) : null}

          {page === 'privacy' || page === 'about' ? (
            <Suspense fallback={null}>
              <OpenAgronomyInfoPages page={page} />
            </Suspense>
          ) : null}
        </WorkspaceSectionBoundary>
      </div>

      {mapInsightsOpen ? (
        <WorkspaceDialog title="Field insights" onClose={() => setMapInsightsOpen(false)}>
          <Suspense fallback={<div role="status" className="dialog-body">Opening field insights…</div>}>
            <FieldMapInsights
              geometry={fieldGeometryToGeoJson(fieldState.fieldGeometry)}
              fieldKey={fieldState.activeFieldContextId || fieldState.scenarioId || 'general'}
              fieldName={fieldState.fieldName}
              recordedAcres={fieldState.field.acres.trim() ? Number(fieldState.field.acres) : null}
              layerIds={mapAnalysisLayers}
              allowNetwork={runtime.networkMode === 'online'}
            />
          </Suspense>
        </WorkspaceDialog>
      ) : null}

      {fieldState.newFieldOpen ? (
        <Suspense fallback={<div role="status">Opening field setup…</div>}>
          <FieldSetupDialog
            onClose={() => fieldState.setNewFieldOpen(false)}
            onSave={fieldState.createFieldFromDraft}
            allowNetwork={runtime.networkMode === 'online'}
            previousRegion={fieldState.storedFields[0]}
            farms={setupFarms}
            initialFarmId={fieldState.newFieldFarmId}
          />
        </Suspense>
      ) : null}

      {evidenceOpen ? (
        <WorkspaceDialog title="Sources & checks" onClose={() => setEvidenceOpen(false)} wide>
          <Suspense fallback={<p role="status">Opening evidence…</p>}>
            <EvidencePage {...evidenceProps} />
          </Suspense>
        </WorkspaceDialog>
      ) : null}
    </main>
  )
}
