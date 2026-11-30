import { useCallback, useEffect, useRef, useState } from 'react'
import { apiGet, apiPatch, apiPost } from '../api'
import type { ModelProfile } from '../ModelSettings'
import { fieldAnswerCapability, type RuntimeAccess } from '../fieldRuntimeAvailability'
import {
  cleanSessionTitle,
  sessionContextValue,
  sessionForField,
  type ConfigResponse,
  type DemoFieldsResponse,
  type FieldProfile,
  type StoredField,
} from '../agronomyAppTypes'
import type { SessionRecord, Turn } from '../types'

export type SessionScope = {
  activeFieldContextId: string
  activeFieldConversationKey: string
  activeFieldRecordUpdatedAt: string
}

export type RecoverySnapshot = {
  fieldId: string
  conversationKey: string
  sessionId: string
  turns: Turn[]
  isAnalyzing: boolean
  savingField: boolean
  revision: number
}

export function useRuntimeSession({
  activeFieldRef,
  activeConversationKeyRef,
  setError,
}: {
  activeFieldRef: React.MutableRefObject<string>
  activeConversationKeyRef: React.MutableRefObject<string>
  setError: (message: string) => void
}) {
  const [sessions, setSessions] = useState<SessionRecord[]>([])
  const [sessionId, setSessionId] = useState('')
  const activeSessionRef = useRef(sessionId)
  activeSessionRef.current = sessionId
  const [turns, setTurns] = useState<Turn[]>([])
  const [evidenceTurnId, setEvidenceTurnId] = useState('')
  const [loadingConversation, setLoadingConversation] = useState(false)
  const [modelId, setModelId] = useState('mock')
  const [modelProfiles, setModelProfiles] = useState<ModelProfile[]>([])
  const [networkMode, setNetworkMode] = useState<'online' | 'offline' | 'unknown'>('unknown')
  const [runtimeAccess, setRuntimeAccess] = useState<RuntimeAccess>('checking')
  const [ragConfig, setRagConfig] = useState('configs/rag.yaml')

  const conversationRequestRef = useRef(0)
  const runtimeRecoveryRequestRef = useRef(0)

  const answerCapability = fieldAnswerCapability(runtimeAccess, networkMode)
  const selectedModelProfile = modelProfiles.find((profile) => profile.id === modelId)
  const selectedModelReady = selectedModelProfile?.local_ready !== false

  const retrieveConversation = useCallback(async (id: string) => {
    const requestId = ++conversationRequestRef.current
    setLoadingConversation(true)
    try {
      const session = await apiGet<SessionRecord>(`/api/sessions/${encodeURIComponent(id)}`)
      if (requestId !== conversationRequestRef.current || activeSessionRef.current !== id) return
      const returnedFieldId = sessionContextValue(session, 'field_context_id')
      if (!sessionForField([session], activeConversationKeyRef.current)
        || (activeFieldRef.current ? Boolean(returnedFieldId && returnedFieldId !== activeFieldRef.current) : Boolean(returnedFieldId))) {
        setError('Saved conversation scope changed. Select the conversation again.')
        return
      }
      const hydrated = { ...session, turns_included: true }
      setTurns(hydrated.turns || [])
      setSessions(current => current.map(item => item.session_id === id ? hydrated : item))
      setError('')
    } catch (cause) {
      if (requestId === conversationRequestRef.current && activeSessionRef.current === id) {
        setError((cause as Error).message)
      }
    } finally {
      if (requestId === conversationRequestRef.current && activeSessionRef.current === id) {
        setLoadingConversation(false)
      }
    }
  }, [activeConversationKeyRef, activeFieldRef, setError])

  const refreshConversation = useCallback(async (isAnalyzing: boolean) => {
    if (sessionId && !isAnalyzing) await retrieveConversation(sessionId)
  }, [retrieveConversation, sessionId])

  useEffect(() => {
    let active = true
    ;(async () => {
      try {
        const [loadedSessions, configs] = await Promise.all([
          apiGet<SessionRecord[]>('/api/sessions?include_archived=true&include_turns=false'),
          apiGet<ConfigResponse>('/api/configs'),
        ])
        if (!active) return
        setSessions(loadedSessions)
        const matchingSession = sessionForField(
          loadedSessions,
          activeConversationKeyRef.current,
          activeFieldRef.current,
        )
        setSessionId(matchingSession?.session_id || '')
        setTurns(matchingSession?.turns || [])
        const nextModels = configs.models.length > 0 ? configs.models : ['mock']
        const nextRagConfigs = configs.rag_configs.length > 0 ? configs.rag_configs : ['configs/rag.yaml']
        const nextProfiles = configs.model_profiles || []
        setModelProfiles(nextProfiles)
        setNetworkMode(
          configs.network?.mode === 'offline'
            ? 'offline'
            : configs.network?.mode === 'online'
              ? 'online'
              : 'unknown',
        )
        setRuntimeAccess('available')
        const readyProfile = nextProfiles.find((profile) => profile.local_ready !== false)
        setModelId(readyProfile?.id || (nextModels.includes('mock') ? 'mock' : nextModels[0]))
        setRagConfig(configs.default_rag_config || nextRagConfigs[0])
      } catch (err) {
        if (!active) return
        setRuntimeAccess('unavailable')
        setError(String((err as Error).message || err))
      }
    })()
    return () => { active = false }
  }, [activeConversationKeyRef, activeFieldRef, setError])

  useEffect(() => {
    conversationRequestRef.current += 1
    setLoadingConversation(false)
    if (sessionId && sessions.find(item => item.session_id === sessionId)?.turns_included === false) {
      void retrieveConversation(sessionId)
    }
    return () => { conversationRequestRef.current += 1 }
  }, [sessionId]) // eslint-disable-line react-hooks/exhaustive-deps

  const ensureSession = useCallback(async ({
    stillCurrent,
    message,
    field,
    fieldName,
    questionSeason,
    scope,
  }: {
    stillCurrent: () => boolean
    message: string
    field: FieldProfile
    fieldName: string
    questionSeason: number | null
    scope: SessionScope
  }): Promise<string> => {
    const currentSession = sessions.find((session) => session.session_id === sessionId)
    if (currentSession && sessionForField([currentSession], scope.activeFieldConversationKey, scope.activeFieldContextId)) {
      return sessionId
    }
    const matchingSession = sessionForField(sessions, scope.activeFieldConversationKey, scope.activeFieldContextId)
    if (matchingSession) {
      setSessionId(matchingSession.session_id)
      setTurns(matchingSession.turns || [])
      return matchingSession.session_id
    }
    const created = await apiPost<SessionRecord>('/api/sessions', {
      title: cleanSessionTitle(message.trim().slice(0, 72), scope.activeFieldContextId ? fieldName || 'Field chat' : 'General chat'),
      tags: ['open-agronomy-agent', scope.activeFieldContextId ? 'field-analysis' : 'general-question'],
      consent: {
        local_trace_capture: true,
        research_export_allowed: true,
        training_export_allowed: false,
      },
      context: {
        crop: field.crop,
        region: field.region,
        jurisdiction: field.jurisdiction,
        notes: field.notes,
        field_season: questionSeason ?? undefined,
        field_context_id: scope.activeFieldContextId || undefined,
        field_conversation_key: scope.activeFieldConversationKey,
        field_record_updated_at: scope.activeFieldRecordUpdatedAt || undefined,
      },
    })
    if (!stillCurrent()) return created.session_id
    setSessions((current) => [created, ...current])
    setSessionId(created.session_id)
    setTurns(created.turns || [])
    return created.session_id
  }, [sessionId, sessions])

  const recoverRuntime = useCallback(async ({
    recoveryViewRef,
    scenarioId,
    savingField,
    loadActiveStoredFieldId,
    onRestoreField,
    onFieldsRecovered,
  }: {
    recoveryViewRef: React.MutableRefObject<RecoverySnapshot>
    scenarioId: string
    savingField: boolean
    loadActiveStoredFieldId: () => string
    onRestoreField: (field: StoredField) => void
    onFieldsRecovered: (payload: DemoFieldsResponse) => void
  }) => {
    const requestId = ++runtimeRecoveryRequestRef.current
    setRuntimeAccess('checking')
    try {
      const [, loadedSessions, configs, payload] = await Promise.all([
        apiGet('/api/health'),
        apiGet<SessionRecord[]>('/api/sessions?include_archived=true&include_turns=false'),
        apiGet<ConfigResponse>('/api/configs'),
        apiGet<DemoFieldsResponse>('/api/fields'),
      ])
      if (requestId !== runtimeRecoveryRequestRef.current) return
      const matchingSession = sessionForField(loadedSessions, activeConversationKeyRef.current, activeFieldRef.current)
      const currentSession = activeSessionRef.current
      const viewRevision = recoveryViewRef.current.revision
      const hydratedSession = matchingSession && !recoveryViewRef.current.isAnalyzing
        ? await apiGet<SessionRecord>(`/api/sessions/${encodeURIComponent(matchingSession.session_id)}`)
        : null
      if (requestId !== runtimeRecoveryRequestRef.current) return
      if (hydratedSession && hydratedSession.session_id !== matchingSession?.session_id) {
        throw new Error('Saved conversation changed during runtime recovery.')
      }
      const viewUnchanged = viewRevision === recoveryViewRef.current.revision && !recoveryViewRef.current.isAnalyzing
      const persistedFieldId = loadActiveStoredFieldId()
      const fieldToRestore = viewUnchanged && persistedFieldId && !activeFieldRef.current && !scenarioId && !savingField
        ? (payload.fields || []).find((field) => (field.field_context_id || field.id) === persistedFieldId)
        : undefined
      const nextModels = configs.models.length > 0 ? configs.models : ['mock']
      const nextProfiles = configs.model_profiles || []
      setSessions((current) => [
        ...loadedSessions.map((session) => {
          const selected = viewUnchanged && session.session_id === hydratedSession?.session_id
            ? { ...hydratedSession, turns_included: true }
            : session
          const existing = current.find((item) => item.session_id === session.session_id)
          return existing?.turns_included && !selected.turns_included ? existing : selected
        }),
        ...current.filter((session) => !loadedSessions.some((loaded) => loaded.session_id === session.session_id)),
      ])
      if (fieldToRestore) onRestoreField(fieldToRestore)
      if (viewUnchanged && (hydratedSession || currentSession !== matchingSession?.session_id)) {
        setSessionId(matchingSession?.session_id || '')
        setTurns(hydratedSession?.turns || matchingSession?.turns || [])
      }
      setModelProfiles(nextProfiles)
      setNetworkMode(configs.network?.mode === 'offline' ? 'offline' : configs.network?.mode === 'online' ? 'online' : 'unknown')
      setModelId((current) => modelProfiles.length > 0 && nextModels.includes(current)
        ? current
        : nextProfiles.find((profile) => profile.local_ready !== false)?.id || nextModels[0])
      setRagConfig(configs.default_rag_config || configs.rag_configs[0] || 'configs/rag.yaml')
      onFieldsRecovered(payload)
      setError('')
      setRuntimeAccess('available')
    } catch (err) {
      if (requestId !== runtimeRecoveryRequestRef.current) return
      setError(String((err as Error).message || err))
      setRuntimeAccess('unavailable')
    }
  }, [activeConversationKeyRef, activeFieldRef, modelProfiles.length, setError])

  const markRuntimeUnavailable = useCallback(() => {
    runtimeRecoveryRequestRef.current += 1
    setRuntimeAccess('unavailable')
  }, [])

  const renameConversation = useCallback(async (id: string, title: string) => {
    const nextTitle = title.trim().slice(0, 120)
    if (!id || !nextTitle) return
    try {
      const updated = await apiPatch<SessionRecord>(`/api/sessions/${encodeURIComponent(id)}`, { title: nextTitle })
      setSessions((current) => current.map((item) => item.session_id === id
        ? {
            ...item,
            ...updated,
            title: updated.title ?? nextTitle,
            turns: updated.turns ?? item.turns,
            turns_included: updated.turns_included ?? item.turns_included,
          }
        : item))
      setError('')
    } catch (err) {
      setError(String((err as Error).message || err))
      throw err
    }
  }, [setError])

  const archiveConversation = useCallback(async (id: string) => {
    if (!id) return
    try {
      const updated = await apiPatch<SessionRecord>(`/api/sessions/${encodeURIComponent(id)}`, {
        archived: true,
        status: 'archived',
      })
      setSessions((current) => current.map((item) => item.session_id === id
        ? { ...item, ...updated, archived: true, status: 'archived' }
        : item))
      if (activeSessionRef.current === id) {
        setSessionId('')
        setTurns([])
        setEvidenceTurnId('')
      }
      setError('')
    } catch (err) {
      setError(String((err as Error).message || err))
      throw err
    }
  }, [setError])

  return {
    sessions,
    setSessions,
    sessionId,
    setSessionId,
    activeSessionRef,
    turns,
    setTurns,
    evidenceTurnId,
    setEvidenceTurnId,
    loadingConversation,
    modelId,
    setModelId,
    modelProfiles,
    setModelProfiles,
    selectedModelProfile,
    selectedModelReady,
    networkMode,
    runtimeAccess,
    setRuntimeAccess,
    markRuntimeUnavailable,
    answerCapability,
    ragConfig,
    retrieveConversation,
    refreshConversation,
    renameConversation,
    archiveConversation,
    ensureSession,
    recoverRuntime,
  }
}
