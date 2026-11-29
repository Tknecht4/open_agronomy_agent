import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { apiGet, apiPost, csrfHeaders } from '../api'
import { rememberConversation } from '../conversationSelection'
import { isRuntimeTransportFailure, type FieldAnswerCapability, type RuntimeAccess } from '../fieldRuntimeAvailability'
import type { FieldGeometry } from '../fieldGeometry'
import type { ModelProfile } from '../ModelSettings'
import {
  clearPhase6ChatDraft,
  loadPhase6ChatDraft,
  savePhase6ChatDraft,
  type Phase6ChatDraft,
} from '../offlineDrafts'
import type { PrivateKnowledgeInspection } from '../PrivateKnowledgePanel'
import { readSseStream, streamProgressFromPayload } from '../sseStream'
import {
  canAskWithReadiness,
  isBoundTurnReadiness,
  matchingTurnReadiness,
  turnReadinessKey,
  type TurnReadinessState,
} from '../turnReadiness'
import {
  fieldContextIntersections,
  fieldContextLayerStatus,
  fieldGeometryToGeoJson,
  freshConversationKey,
  geometrySummary,
  privateKnowledgeForQuestion,
  representativePointForGeometry,
  sampleConversationKey,
  sessionContextValue,
  sessionForField,
  storedFieldConversationKey,
  type DemoMode,
  type FieldProfile,
  type GeoPriorCandidate,
  type OfficialLayerStatus,
  type RegionalIntersection,
  type SampleProfile,
  type StreamProgressStep,
} from '../agronomyAppTypes'
import type { SessionRecord, Turn } from '../types'
import type { RecoverySnapshot, SessionScope } from './useRuntimeSession'

export function useTurnSubmission({
  mode,
  modelId,
  selectedModelProfile,
  selectedModelReady,
  ragConfig,
  answerCapability,
  fieldsHydrated,
  savingField,
  loadingConversation,
  questionContextRequiresSave,
  readinessContextRevision,
  field,
  fieldName,
  scenarioId,
  activeScenario,
  fieldGeometry,
  primaryGeoCandidate,
  officialIntersections,
  officialLayerStatus,
  privateKnowledge,
  activeFieldContextId,
  activeFieldConversationKey,
  setActiveFieldConversationKey,
  activeFieldRecordUpdatedAt,
  chosenQuestionSeason,
  setQuestionSeason,
  activeFieldRef,
  activeConversationKeyRef,
  activeFieldRecordUpdatedAtRef,
  sessions,
  setSessions,
  sessionId,
  setSessionId,
  activeSessionRef,
  turns,
  setTurns,
  setEvidenceTurnId,
  setRuntimeAccess,
  setError,
  ensureSession,
  retrieveConversation,
  recoveryViewRef,
  followConversationRef,
  onStartNewField,
  onNavigateAnalyze,
  onTurnCompleted,
  isAnalyzing,
  setIsAnalyzing,
  status,
  setStatus,
}: {
  mode: DemoMode
  modelId: string
  selectedModelProfile: ModelProfile | undefined
  selectedModelReady: boolean
  ragConfig: string
  answerCapability: FieldAnswerCapability
  fieldsHydrated: boolean
  savingField: boolean
  loadingConversation: boolean
  questionContextRequiresSave: boolean
  readinessContextRevision: number
  field: FieldProfile
  fieldName: string
  scenarioId: string
  activeScenario: SampleProfile
  fieldGeometry: FieldGeometry
  primaryGeoCandidate: GeoPriorCandidate | null
  officialIntersections: RegionalIntersection[]
  officialLayerStatus: OfficialLayerStatus[]
  privateKnowledge: PrivateKnowledgeInspection[]
  activeFieldContextId: string
  activeFieldConversationKey: string
  setActiveFieldConversationKey: (key: string) => void
  activeFieldRecordUpdatedAt: string
  chosenQuestionSeason: number | null
  setQuestionSeason: (season: number | null) => void
  activeFieldRef: React.MutableRefObject<string>
  activeConversationKeyRef: React.MutableRefObject<string>
  activeFieldRecordUpdatedAtRef: React.MutableRefObject<string>
  sessions: SessionRecord[]
  setSessions: React.Dispatch<React.SetStateAction<SessionRecord[]>>
  sessionId: string
  setSessionId: (id: string) => void
  activeSessionRef: React.MutableRefObject<string>
  turns: Turn[]
  setTurns: React.Dispatch<React.SetStateAction<Turn[]>>
  setEvidenceTurnId: (id: string) => void
  setRuntimeAccess: (access: RuntimeAccess) => void
  setError: (text: string) => void
  ensureSession: (args: {
    stillCurrent: () => boolean
    message: string
    field: FieldProfile
    fieldName: string
    questionSeason: number | null
    scope: SessionScope
  }) => Promise<string>
  retrieveConversation: (id: string) => Promise<void>
  recoveryViewRef: React.MutableRefObject<RecoverySnapshot>
  followConversationRef: React.MutableRefObject<boolean>
  onStartNewField: () => void
  onNavigateAnalyze: () => void
  onTurnCompleted: () => void
  isAnalyzing: boolean
  setIsAnalyzing: React.Dispatch<React.SetStateAction<boolean>>
  status: string
  setStatus: React.Dispatch<React.SetStateAction<string>>
}) {
  const [message, setMessage] = useState('')
  const [draftHydratedFor, setDraftHydratedFor] = useState('')
  const [draftImagery, setDraftImagery] = useState<Phase6ChatDraft['imagery']>()
  const [turnReadiness, setTurnReadiness] = useState<TurnReadinessState | null>(null)
  const [streamDraft, setStreamDraft] = useState('')
  const [streamProgress, setStreamProgress] = useState<StreamProgressStep[]>([])
  const [pendingQuestion, setPendingQuestion] = useState('')
  const [visibleTurnCount, setVisibleTurnCount] = useState(20)

  const submissionEpochRef = useRef(0)
  const inflightSessionIdRef = useRef('')
  const inflightSubmissionRef = useRef<{ sessionId: string; payloadKey: string; operationId: string } | null>(null)
  const uncertainSubmissionsRef = useRef<Array<{ sessionId: string; payloadKey: string; operationId: string }>>([])

  const selectedImagery = activeFieldContextId && draftHydratedFor === activeFieldConversationKey
    ? draftImagery : undefined
  const questionSeason = chosenQuestionSeason ?? selectedImagery?.season ?? null

  const conversationBaseKey = activeFieldContextId
    ? storedFieldConversationKey(activeFieldContextId)
    : scenarioId ? sampleConversationKey(scenarioId) : 'general'

  const rememberUncertainSubmission = useCallback((submission: { sessionId: string; payloadKey: string; operationId: string }) => {
    uncertainSubmissionsRef.current = [
      ...uncertainSubmissionsRef.current.filter(item =>
        item.sessionId !== submission.sessionId || item.payloadKey !== submission.payloadKey),
      submission,
    ].slice(-8)
  }, [])

  const leaveSubmissionView = useCallback(() => {
    submissionEpochRef.current += 1
    if (inflightSubmissionRef.current) rememberUncertainSubmission(inflightSubmissionRef.current)
    inflightSubmissionRef.current = null
    if (inflightSessionIdRef.current) {
      const previousSessionId = inflightSessionIdRef.current
      setSessions((current) => current.map((session) => session.session_id === previousSessionId
        ? { ...session, turns_included: false } : session))
      inflightSessionIdRef.current = ''
    }
    setIsAnalyzing(false)
    setPendingQuestion('')
    setStreamDraft('')
    setStreamProgress([])
  }, [rememberUncertainSubmission, setSessions])

  useEffect(() => {
    const saved = loadPhase6ChatDraft(activeFieldConversationKey)
    setMessage(saved?.message || '')
    const imagery = saved?.imagery
    setDraftImagery(typeof imagery?.jobId === 'string' ? { jobId: imagery.jobId, season: imagery.season } : undefined)
    setDraftHydratedFor(activeFieldConversationKey)
  }, [activeFieldConversationKey])

  useEffect(() => {
    if (draftHydratedFor !== activeFieldConversationKey) return
    savePhase6ChatDraft(activeFieldConversationKey, message, { imagery: draftImagery })
  }, [activeFieldConversationKey, draftHydratedFor, message, draftImagery])

  const questionPayload = {
    message,
    mode,
    imagery_job_id: selectedImagery?.jobId,
    model_id: mode === 'mock' || modelId === 'mock' ? undefined : modelId,
    rag_config: mode === 'baseline' ? undefined : ragConfig,
    max_tokens: selectedModelProfile?.max_tokens || 240,
    session_context: {
      crop: field.crop,
      region: field.region,
      jurisdiction: field.jurisdiction,
      concern: field.concern,
      field_season: questionSeason ?? undefined,
      field_context_id: activeFieldContextId || undefined,
      field_conversation_key: activeFieldConversationKey,
      field_record_updated_at: activeFieldRecordUpdatedAt || undefined,
      field_context: {
        enable_public_adapters: fieldGeometry.kind !== 'none',
        crop: field.crop,
        region: field.region,
        jurisdiction: field.jurisdiction,
        concern: field.concern,
        field_season: questionSeason ?? undefined,
        field_context_id: activeFieldContextId || undefined,
        field_conversation_key: activeFieldConversationKey,
        field_record_updated_at: activeFieldRecordUpdatedAt || undefined,
        geometry: fieldGeometryToGeoJson(fieldGeometry),
        representative_point: representativePointForGeometry(fieldGeometry),
        geometry_summary: geometrySummary(fieldGeometry),
        regional_context: primaryGeoCandidate
          ? `${primaryGeoCandidate.system} ${primaryGeoCandidate.code} ${primaryGeoCandidate.name}`
          : fieldGeometry.kind === 'none' ? '' : activeScenario.mlra,
        regional_intersections: fieldContextIntersections(officialIntersections),
        official_layer_status: fieldContextLayerStatus(officialLayerStatus),
        upload_warnings: [] as string[],
        selected_upload_feature: undefined,
      },
      workspace_retrieved_docs: privateKnowledgeForQuestion(privateKnowledge, message),
      ephemeral_private_source_summary: privateKnowledge.map((item) => ({
        filename: item.filename,
        raw_sha256: item.raw_sha256,
        chunk_count: item.chunks.length,
      })),
    },
    trace_options: {
      store_prompt_messages: privateKnowledge.length === 0,
      store_retrieved_text: privateKnowledge.length === 0,
      redaction_mode: 'none',
    },
  }

  const currentPreviewSession = sessions.find(session => session.session_id === sessionId)
  const previewSessionId = currentPreviewSession && sessionForField([currentPreviewSession], activeFieldConversationKey, activeFieldContextId)
    ? sessionId : sessionForField(sessions, activeFieldConversationKey, activeFieldContextId)?.session_id
  const readinessKey = turnReadinessKey(previewSessionId, questionPayload, {
    revision: readinessContextRevision,
    turns: turns.map(turn => turn.turn_id),
  })
  const questionPayloadKey = JSON.stringify(questionPayload)
  const currentQuestionPayloadKeyRef = useRef(questionPayloadKey)
  currentQuestionPayloadKeyRef.current = questionPayloadKey

  const currentReadiness = matchingTurnReadiness(turnReadiness, readinessKey)
  const checkingTurnReadiness = turnReadiness?.key === readinessKey && turnReadiness.status === 'checking'
  const questionModelReady = canAskWithReadiness(selectedModelReady, turnReadiness, readinessKey)
  const showModelReadinessNotice = !selectedModelReady && !isAnalyzing && answerCapability.canGenerateAnswer
    && fieldsHydrated && !questionContextRequiresSave && !savingField && !loadingConversation

  useEffect(() => {
    if (!message.trim() || !answerCapability.canGenerateAnswer || !fieldsHydrated || questionContextRequiresSave || savingField || loadingConversation) {
      setTurnReadiness(null)
      return
    }
    let cancelled = false
    const requestId = globalThis.crypto.randomUUID()
    setTurnReadiness({ key: readinessKey, status: 'checking' })
    const timer = window.setTimeout(() => {
      void apiPost<unknown>('/api/turn-readiness', { request_id: requestId, session_id: previewSessionId || null, turn: questionPayload })
        .then(result => {
          if (cancelled) return
          setTurnReadiness(isBoundTurnReadiness(result, requestId, previewSessionId, questionPayload)
            ? { key: readinessKey, status: 'received', result }
            : { key: readinessKey, status: 'failed' })
        }).catch(() => {
          if (!cancelled) setTurnReadiness({ key: readinessKey, status: 'failed' })
        })
    }, 150)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [readinessKey, answerCapability.canGenerateAnswer, fieldsHydrated, questionContextRequiresSave, savingField, loadingConversation]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!sessionId) return
    const selected = sessionForField(sessions.filter(item => item.session_id === sessionId), activeFieldConversationKey, activeFieldContextId)
    if (!selected) return
    const season = (selected.context as Record<string, unknown> | undefined)?.field_season
    setQuestionSeason(activeFieldContextId && typeof season === 'number' ? season : null)
  }, [sessionId, sessions, activeFieldConversationKey, activeFieldContextId, setQuestionSeason])

  const resetChat = useCallback(() => {
    leaveSubmissionView()
    const baseConversationKey = activeFieldContextId
      ? storedFieldConversationKey(activeFieldContextId)
      : scenarioId ? sampleConversationKey(scenarioId) : 'general'
    clearPhase6ChatDraft(activeFieldConversationKey)
    const nextConversationKey = freshConversationKey(baseConversationKey)
    rememberConversation(baseConversationKey, nextConversationKey)
    setActiveFieldConversationKey(nextConversationKey)
    setSessionId('')
    setTurns([])
    setEvidenceTurnId('')
    setMessage('')
    setStreamDraft('')
    setStreamProgress([])
    setPendingQuestion('')
    setError('')
    setStatus('Fresh chat ready')
  }, [activeFieldContextId, activeFieldConversationKey, leaveSubmissionView, scenarioId, setActiveFieldConversationKey, setError, setEvidenceTurnId, setSessionId, setTurns])

  const openSavedConversation = useCallback((id: string) => {
    const selected = sessions.find((session) => session.session_id === id)
    if (!selected) return
    const savedSeason = (selected.context as Record<string, unknown> | undefined)?.field_season
    setQuestionSeason(typeof savedSeason === 'number' ? savedSeason : null)
    const key = sessionContextValue(selected, 'field_conversation_key')
    const selectedBase = key === 'general' || key.startsWith('general:chat:') ? 'general' : conversationBaseKey
    if (selectedBase === 'general' && conversationBaseKey !== 'general') onStartNewField()
    if (selectedBase !== 'general' && !sessionForField([selected], key, activeFieldContextId)) return
    leaveSubmissionView()
    rememberConversation(selectedBase, key)
    setActiveFieldConversationKey(key)
    setSessionId(id)
    setTurns(selected.turns_included === false ? [] : selected.turns || [])
    setEvidenceTurnId('')
    setStreamDraft('')
    setStreamProgress([])
    setPendingQuestion('')
    setVisibleTurnCount(20)
    setError('')
    setStatus('Saved chat selected')
    onNavigateAnalyze()
  }, [activeFieldContextId, conversationBaseKey, leaveSubmissionView, onNavigateAnalyze, onStartNewField, sessions, setActiveFieldConversationKey, setError, setEvidenceTurnId, setQuestionSeason, setSessionId, setTurns])

  const sendQuestion = async (event: FormEvent) => {
    event.preventDefault()
    if (isAnalyzing || savingField || loadingConversation || !fieldsHydrated || questionContextRequiresSave || !message.trim()) {
      return
    }
    if (!answerCapability.canGenerateAnswer) {
      savePhase6ChatDraft(activeFieldConversationKey, message, { imagery: draftImagery })
      setStatus('Notes only')
      setError('The local agronomy runtime is unavailable. Your question draft remains on this device; reconnect to the prepared runtime before asking.')
      return
    }
    if (!questionModelReady) {
      savePhase6ChatDraft(activeFieldConversationKey, message, { imagery: draftImagery })
      setStatus('Model setup required')
      setError('This question needs the selected model, or a current server calculation-readiness check. Your draft remains on this device.')
      return
    }
    const submissionPayloadKey = questionPayloadKey
    const submissionEpoch = ++submissionEpochRef.current
    const submissionFieldId = activeFieldContextId
    const submissionConversationKey = activeFieldConversationKey
    const submissionFieldRecordUpdatedAt = activeFieldRecordUpdatedAt
    const stillCurrent = () => currentQuestionPayloadKeyRef.current === submissionPayloadKey
      && submissionEpochRef.current === submissionEpoch
      && activeFieldRef.current === submissionFieldId
      && activeConversationKeyRef.current === submissionConversationKey
      && activeFieldRecordUpdatedAtRef.current === submissionFieldRecordUpdatedAt
    let submitted: { sessionId: string; payloadKey: string; operationId: string } | null = null
    let completedTurn: Turn | null = null
    let appliedCompleted = false
    let dispatched = false
    let rejectedByServer = false
    followConversationRef.current = true
    setError('')
    setStatus(activeFieldContextId || scenarioId ? 'Analyzing field context' : 'Analyzing question')
    setIsAnalyzing(true)
    setPendingQuestion(message.trim())
    setStreamDraft('')
    setStreamProgress([
      {
        label: 'Submitting question',
        detail: activeFieldContextId || scenarioId
          ? 'Sending the question and selected field context to the local agent.'
          : 'Sending the general question to the local agent.',
        progress: 4,
        elapsedMs: 0,
        kind: 'step',
        stageId: 'client.submit',
        status: 'ok',
        category: 'request',
      },
    ])
    try {
      const id = await ensureSession({
        stillCurrent,
        message,
        field,
        fieldName,
        questionSeason,
        scope: { activeFieldContextId, activeFieldConversationKey, activeFieldRecordUpdatedAt },
      })
      if (!stillCurrent()) return
      const payload = questionPayload
      const payloadKey = JSON.stringify(payload)
      const previous = uncertainSubmissionsRef.current.find(item => item.sessionId === id && item.payloadKey === payloadKey)
      if (!previous && uncertainSubmissionsRef.current.length >= 8) {
        const pendingSessions = [...new Set(uncertainSubmissionsRef.current.map(item => item.sessionId))]
        let refreshed: SessionRecord[]
        try {
          refreshed = await Promise.all(pendingSessions.map(pendingId =>
            apiGet<SessionRecord>(`/api/sessions/${encodeURIComponent(pendingId)}`)))
        } catch {
          throw new Error('Could not verify earlier interrupted requests. Reconnect and refresh their saved conversations before sending another question.')
        }
        if (!stillCurrent()) return
        const completedIds = new Set(refreshed.flatMap(session => (session.turns || [])
          .map(turn => turn.metadata?.client_operation_id).filter((value): value is string => Boolean(value))))
        uncertainSubmissionsRef.current = uncertainSubmissionsRef.current.filter(item => !completedIds.has(item.operationId))
        if (uncertainSubmissionsRef.current.length >= 8) {
          throw new Error('Eight earlier requests still have no saved answer receipt. Reopen and refresh those conversations before sending another question.')
        }
      }
      const operationId = previous ? previous.operationId : globalThis.crypto.randomUUID()
      submitted = { sessionId: id, payloadKey, operationId }
      let recoveredSession: SessionRecord | null = null
      if (previous) {
        recoveredSession = await apiGet<SessionRecord>(`/api/sessions/${encodeURIComponent(id)}`)
        if (!stillCurrent()) return
        completedTurn = recoveredSession.turns?.find(turn => turn.metadata?.client_operation_id === operationId) || null
      }
      if (!completedTurn) {
        let readinessBinding: string | undefined
        if (selectedImagery || !selectedModelReady || currentReadiness?.requires_model === false) {
          const requestId = globalThis.crypto.randomUUID()
          const finalReadiness = await apiPost<unknown>('/api/turn-readiness', { request_id: requestId, session_id: id, turn: payload })
          if (!stillCurrent()) return
          if (!isBoundTurnReadiness(finalReadiness, requestId, id, payload)) {
            throw new Error(selectedImagery
              ? 'Could not verify the selected analysis. Your question draft remains on this device.'
              : 'Could not verify current calculation readiness. Your question draft remains on this device.')
          }
          if (!selectedModelReady && finalReadiness.requires_model !== false) {
            throw new Error('This question now needs the selected model. Complete model setup or provide a complete calculation request.')
          }
          readinessBinding = finalReadiness.readiness_binding
        }
        dispatched = true
        inflightSubmissionRef.current = submitted
        inflightSessionIdRef.current = id
        const response = await fetch(`/api/sessions/${id}/turns/stream`, {
          method: 'POST',
          headers: { 'content-type': 'application/json', ...csrfHeaders() },
          body: JSON.stringify({ ...payload, readiness_binding: readinessBinding, client_operation_id: operationId }),
        })
        if (!stillCurrent()) {
          await response.body?.cancel().catch(() => undefined)
          return
        }
        if (!response.ok) {
          rejectedByServer = response.status >= 400 && response.status < 500
          throw new Error(`${response.status}: ${await response.text()}`)
        }
        let streamError = ''
        await readSseStream(response, (streamEvent) => {
          if (!stillCurrent()) return
          if (streamEvent.event === 'progress.step' || streamEvent.event === 'progress.heartbeat') {
            const nextStep = streamProgressFromPayload(
              streamEvent.payload,
              streamEvent.event === 'progress.heartbeat' ? 'heartbeat' : 'step',
            )
            setStreamProgress((current) => [...current, nextStep].slice(-12))
            setStatus(nextStep.label)
          }
          if (streamEvent.event === 'generation.token') {
            setStatus('Writing answer')
            const token = typeof streamEvent.payload.token === 'string' ? streamEvent.payload.token : ''
            if (token) setStreamDraft((current) => `${current}${token}`)
          }
          if (streamEvent.event === 'error') {
            streamError = String(streamEvent.payload.message || 'generation failed')
          }
          if (streamEvent.event === 'answer.completed' && streamEvent.payload.turn && typeof streamEvent.payload.turn === 'object') {
            const receivedTurn = streamEvent.payload.turn as Turn
            if (receivedTurn.session_id && receivedTurn.session_id !== id
              || receivedTurn.metadata?.client_operation_id && receivedTurn.metadata.client_operation_id !== operationId
              || streamEvent.payload.turn_id && streamEvent.payload.turn_id !== receivedTurn.turn_id) {
              streamError = 'The answer receipt belongs to a different request. Refresh this conversation before trying again.'
              completedTurn = null
            } else {
              completedTurn = receivedTurn
            }
          }
        })
        if (!stillCurrent()) return
        if (streamError) throw new Error(streamError)
      }
      if (!stillCurrent()) return
      if (completedTurn) {
        const savedTurn = completedTurn as Turn
        const recoveredTurns = recoveredSession?.turns?.some(turn => turn.turn_id === savedTurn.turn_id)
          ? recoveredSession.turns : null
        setTurns((current) => recoveredTurns || (current.some(turn => turn.turn_id === savedTurn.turn_id) ? current : [...current, savedTurn]))
        setEvidenceTurnId(savedTurn.turn_id)
        setSessions((current) => current.map((session) => session.session_id === id
          ? recoveredSession && recoveredTurns
            ? { ...recoveredSession, turns_included: true }
            : {
                ...session,
                turns: (session.turns || []).some(turn => turn.turn_id === savedTurn.turn_id)
                  ? session.turns : [...(session.turns || []), savedTurn],
              }
          : session))
        appliedCompleted = true
        uncertainSubmissionsRef.current = uncertainSubmissionsRef.current.filter(item => item.operationId !== operationId)
        inflightSubmissionRef.current = null
        setStreamDraft('')
      } else {
        throw new Error('The connection ended before the answer receipt arrived. Your question is preserved. Refresh this conversation before trying again; the answer may already be saved.')
      }
      onTurnCompleted()
      setRuntimeAccess('available')
      clearPhase6ChatDraft(submissionConversationKey)
      setDraftImagery(undefined)
      setMessage('')
      setStatus('Answer ready')
      onNavigateAnalyze()
    } catch (err) {
      if (!stillCurrent()) return
      if (submitted && dispatched && !appliedCompleted && !rejectedByServer) rememberUncertainSubmission(submitted)
      inflightSubmissionRef.current = null
      if (isRuntimeTransportFailure(err)) setRuntimeAccess('unavailable')
      setStatus('Needs attention')
      setError(String((err as Error).message || err))
    } finally {
      if (stillCurrent()) {
        inflightSessionIdRef.current = ''
        inflightSubmissionRef.current = null
        setIsAnalyzing(false)
        setPendingQuestion('')
      } else if (submissionEpochRef.current === submissionEpoch) {
        leaveSubmissionView()
      } else if (submitted && dispatched) {
        const settledSessionId = submitted.sessionId
        setSessions((current) => current.map((session) => session.session_id === settledSessionId
          ? { ...session, turns_included: false } : session))
        if (!recoveryViewRef.current.isAnalyzing && activeSessionRef.current === settledSessionId
          && activeFieldRef.current === submissionFieldId
          && activeConversationKeyRef.current === submissionConversationKey) {
          void retrieveConversation(settledSessionId)
        }
      }
    }
  }

  return {
    message,
    setMessage,
    draftImagery,
    setDraftImagery,
    selectedImagery,
    questionSeason,
    conversationBaseKey,
    currentReadiness,
    checkingTurnReadiness,
    questionModelReady,
    showModelReadinessNotice,
    status,
    setStatus,
    isAnalyzing,
    pendingQuestion,
    streamDraft,
    streamProgress,
    visibleTurnCount,
    setVisibleTurnCount,
    leaveSubmissionView,
    sendQuestion,
    resetChat,
    openSavedConversation,
  }
}
