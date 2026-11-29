import { useState, type ChangeEvent } from 'react'
import { apiGet, csrfHeaders } from './api'

type SyncExport = {
  schema_version: 'open_agronomy_agent.field_event_sync.v1'
  field_context_id: string
  base_head_sha256: string | null
  head_sha256: string | null
  event_count: number
  events: Array<Record<string, unknown>>
}

type SyncResult = {
  status: 'imported' | 'already_applied'
  imported_event_count: number
  chain: { valid: boolean; head_sha256?: string | null }
}

type ConflictDetail = {
  code?: string
  message?: string
  requested_base_head_sha256?: string | null
  local_head_sha256?: string | null
  resolution?: string
}

const MAX_SYNC_FILE_BYTES = 2_000_000
const DEVICE_KEY = 'open-agronomy-agent.field-sync-device.v1'

function deviceLabel(): string {
  const existing = window.localStorage.getItem(DEVICE_KEY)
  if (existing) return existing
  const random = typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`
  const created = `browser-${random}`
  window.localStorage.setItem(DEVICE_KEY, created)
  return created
}

function saveJson(filename: string, payload: unknown): void {
  const url = URL.createObjectURL(
    new Blob([`${JSON.stringify(payload, null, 2)}\n`], { type: 'application/json' }),
  )
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export function FieldRecordTransfer({
  fieldContextId,
  onImported,
}: {
  fieldContextId: string
  onImported: () => void | Promise<void>
}) {
  const [status, setStatus] = useState('Export or import private field records.')
  const [busy, setBusy] = useState(false)
  const [conflict, setConflict] = useState<ConflictDetail | null>(null)

  const exportBranch = async () => {
    if (!fieldContextId) return
    setBusy(true)
    setConflict(null)
    setStatus('Preparing records.')
    try {
      const exported = await apiGet<SyncExport>(
        `/api/demo/fields/${encodeURIComponent(fieldContextId)}/events/sync`,
      )
      if (!exported.event_count) {
        setStatus('No records to export.')
        return
      }
      saveJson(
        `field-records-${fieldContextId.slice(0, 8)}-${new Date().toISOString().slice(0, 10)}.json`,
        {
          schema_version: exported.schema_version,
          source_device_id: deviceLabel(),
          base_head_sha256: exported.base_head_sha256,
          events: exported.events,
        },
      )
      setStatus(`${exported.event_count} records exported. Keep the file private.`)
    } catch (error) {
      setStatus(`Export failed: ${String((error as Error).message || error)}`)
    } finally {
      setBusy(false)
    }
  }

  const importBranch = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file || !fieldContextId) return
    setBusy(true)
    setConflict(null)
    setStatus('Validating field records.')
    try {
      if (file.size > MAX_SYNC_FILE_BYTES) throw new Error('File exceeds the 2 MB limit.')
      const envelope = JSON.parse(await file.text()) as Record<string, unknown>
      if (
        envelope.schema_version !== 'open_agronomy_agent.field_event_sync.v1'
        || !Array.isArray(envelope.events)
        || !envelope.events.length
      ) {
        throw new Error('This is not a non-empty Open Agronomy field-record file.')
      }
      if (envelope.events.some((item) => (
        !item
        || typeof item !== 'object'
        || (item as Record<string, unknown>).field_context_id !== fieldContextId
      ))) {
        throw new Error('The branch belongs to a different field.')
      }
      const response = await fetch(
        `/api/demo/fields/${encodeURIComponent(fieldContextId)}/events/sync`,
        {
          method: 'POST',
          headers: { 'content-type': 'application/json', ...csrfHeaders() },
          body: JSON.stringify(envelope),
        },
      )
      const payload = await response.json() as SyncResult | { detail?: ConflictDetail }
      if (!response.ok) {
        const detail = 'detail' in payload ? payload.detail || {} : {}
        if (response.status === 409 && detail.code === 'divergent_head') {
          setConflict(detail)
          setStatus('Branch conflict. No records were changed.')
          return
        }
        throw new Error(detail.message || `Import failed with status ${response.status}.`)
      }
      const result = payload as SyncResult
      setStatus(
        result.status === 'already_applied'
          ? 'Branch already applied; no duplicates added.'
          : `${result.imported_event_count} records imported with a valid chain.`,
      )
      await onImported()
    } catch (error) {
      setStatus(`Import failed: ${String((error as Error).message || error)}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <details className="workspace-disclosure field-sync-panel">
      <summary>Move field records between devices</summary>
      <p>
        Append-only records only. Answers and traces remain in local workspace export. Conflicts never overwrite a branch.
      </p>
      <div className="field-history-actions">
        <button type="button" disabled={busy} onClick={() => void exportBranch()}>
          Export records
        </button>
        <label>
          Import records
          <input
            type="file"
            accept=".json,application/json"
            disabled={busy}
            onChange={(event) => void importBranch(event)}
          />
        </label>
      </div>
      <p role="status">{status}</p>
      {conflict ? (
        <div className="demo-alert" role="alert">
          <strong>Keep both files. Nothing was overwritten.</strong>
          <p>{conflict.resolution || 'Export the current branch, compare both histories, then add a note or correction.'}</p>
          <small>
            Local {conflict.local_head_sha256?.slice(0, 12) || 'empty'}
            {' · '}Incoming base {conflict.requested_base_head_sha256?.slice(0, 12) || 'empty'}
          </small>
        </div>
      ) : null}
      <small>Export device labels are descriptive, not authenticated.</small>
    </details>
  )
}
