import { useEffect, useRef, useState } from 'react'
import { Download, RotateCcw, Upload } from 'lucide-react'
import { apiUpload, csrfHeaders } from './api'
import { WorkspaceDialog } from './WorkspaceDialog'
import './InfoPages.css'

const dataBoundaries = [
  {
    title: 'Local-first field data',
    body:
      'Drawn and uploaded fields, field records, conversations, answers, and traces stay on your machine in the local SQLite workspace. Exact geometry stays in the field record and is omitted from operational answer traces.',
  },
  {
    title: 'Backups & exports',
    body:
      'Backups and JSON exports are created only when you download them. Store exported archives privately; they contain your local farms, fields, records, and conversations.',
  },
  {
    title: 'Training boundary',
    body:
      'Your local workspace data is never sent for training. Evaluation cases and answers are kept separate from runtime retrieval, knowledge graphs, and workspace storage.',
  },
  {
    title: 'Public sources',
    body:
      'Public weather, soil, crop-cover, and regional lookups run only in online mode when requested, and each answer records which sources were checked.',
  },
  {
    title: 'Storage & security',
    body:
      'No usage telemetry is sent. Local SQLite is not application-encrypted: protect this machine with disk encryption (such as FileVault) and private file permissions.',
  },
]

const VALID_EXPORT_SCHEMAS = new Set([
  'open_agronomy_agent.workspace_export.v1',
])

type RestoreReceiptPayload = {
  restored?: boolean
  backup_id?: string
  counts?: Record<string, unknown>
  restored_counts?: Record<string, unknown>
  farms?: number
  fields?: number
  records?: number
  sessions?: number
  farm_count?: number
  field_count?: number
  record_count?: number
  session_count?: number
}

type RestoreSummary = {
  backupId: string
  counts: Array<{ label: string; value: number }>
}

const filenameFromDisposition = (header: string | null, fallback: string): string => {
  if (!header) return fallback
  const match = /filename="?([^";\n]+)"?/i.exec(header)
  return match?.[1]?.trim() || fallback
}

const parseRestoreReceipt = (payload: RestoreReceiptPayload): RestoreSummary => {
  const source = payload.counts || payload.restored_counts || payload
  const readCount = (...keys: string[]): number | null => {
    for (const key of keys) {
      const candidate = (source as Record<string, unknown>)?.[key] ?? (payload as Record<string, unknown>)?.[key]
      if (typeof candidate === 'number' && Number.isFinite(candidate) && candidate >= 0) {
        return candidate
      }
    }
    return null
  }
  const counts: Array<{ label: string; value: number }> = []
  const farms = readCount('farms', 'farm_count')
  const fields = readCount('fields', 'field_count')
  const records = readCount('records', 'record_count', 'events', 'event_count')
  const sessions = readCount('sessions', 'session_count', 'conversations')
  if (farms !== null) counts.push({ label: 'Farms', value: farms })
  if (fields !== null) counts.push({ label: 'Fields', value: fields })
  if (records !== null) counts.push({ label: 'Field records', value: records })
  if (sessions !== null) counts.push({ label: 'Conversations', value: sessions })
  return {
    backupId: typeof payload.backup_id === 'string' ? payload.backup_id : '',
    counts,
  }
}

const triggerBlobDownload = (blob: Blob, filename: string) => {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

function PrivacyPage() {
  const [backingUp, setBackingUp] = useState(false)
  const [backupStatus, setBackupStatus] = useState('')
  const [backupError, setBackupError] = useState('')
  const [pendingRestoreFile, setPendingRestoreFile] = useState<File | null>(null)
  const [restoring, setRestoring] = useState(false)
  const [restoreReceipt, setRestoreReceipt] = useState<RestoreSummary | null>(null)
  const [exporting, setExporting] = useState(false)
  const [exportStatus, setExportStatus] = useState('')
  const reloadTimerRef = useRef<number | null>(null)

  useEffect(() => () => {
    if (reloadTimerRef.current !== null) window.clearTimeout(reloadTimerRef.current)
  }, [])

  const downloadBackup = async () => {
    setBackingUp(true)
    setBackupStatus('')
    setBackupError('')
    try {
      const response = await fetch('/api/workspace/backup', {
        method: 'POST',
        headers: csrfHeaders(),
        cache: 'no-store',
      })
      if (response.status === 401) {
        throw new Error('Workspace backup requires an active local session. Your local workspace has not changed.')
      }
      if (!response.ok) {
        throw new Error('Workspace backup could not be prepared. Try again when the local server is available.')
      }
      const blob = await response.blob()
      const defaultName = `open-agronomy-backup-${new Date().toISOString().slice(0, 10)}.zip`
      const filename = filenameFromDisposition(response.headers?.get?.('content-disposition') ?? null, defaultName)
      triggerBlobDownload(blob, filename)
      setBackupStatus(`Workspace backup downloaded (${filename}).`)
    } catch (error) {
      setBackupError(error instanceof Error ? error.message : 'Workspace backup is unavailable.')
    } finally {
      setBackingUp(false)
    }
  }

  const confirmRestore = async () => {
    if (!pendingRestoreFile || restoring) return
    setRestoring(true)
    setBackupError('')
    setBackupStatus('')
    try {
      const form = new FormData()
      form.append('file', pendingRestoreFile)
      const payload = await apiUpload<RestoreReceiptPayload>('/api/workspace/restore', form)
      const summary = parseRestoreReceipt(payload)
      setPendingRestoreFile(null)
      setRestoreReceipt(summary)
      reloadTimerRef.current = window.setTimeout(() => {
        window.location.reload()
      }, 2500)
    } catch (error) {
      setPendingRestoreFile(null)
      setBackupError(
        error instanceof Error
          ? error.message
          : 'Could not restore this backup archive. Your current workspace was left unchanged.',
      )
    } finally {
      setRestoring(false)
    }
  }

  const exportWorkspace = async () => {
    setExporting(true)
    setExportStatus('')
    try {
      const response = await fetch('/api/workspace/export', { cache: 'no-store' })
      if (response.status === 401) throw new Error('Workspace export requires an active local session. Your local field records have not changed.')
      if (!response.ok) throw new Error('Workspace export could not be prepared. Try again when the local server is available.')
      const payload = await response.json()
      if (!VALID_EXPORT_SCHEMAS.has(payload?.schema_version)) {
        throw new Error('The server did not return a workspace export. Check the server connection and try again.')
      }
      triggerBlobDownload(
        new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }),
        `open-agronomy-workspace-${new Date().toISOString().slice(0, 10)}.json`,
      )
      setExportStatus('Workspace JSON downloaded.')
    } catch (error) {
      setExportStatus(error instanceof Error ? error.message : 'Workspace export is unavailable. Try again when the local server is available.')
    } finally {
      setExporting(false)
    }
  }

  return (
    <div className="privacy-page">
      <section className="privacy-hero">
        <h2>Local-first data boundary</h2>
        <p>
          Open Agronomy Agent runs locally on your machine. Your farms, fields, records, and conversations stay in your
          local workspace, backups and exports are user-initiated, and external public API calls occur only in online
          mode when you request them.
        </p>
      </section>
      <section className="privacy-grid">
        {dataBoundaries.map((item) => (
          <article key={item.title}>
            <strong>{item.title}</strong>
            <p>{item.body}</p>
          </article>
        ))}
      </section>
      <section className="privacy-flow">
        <h2>What leaves this machine</h2>
        <div>
          <article>
            <span>Offline mode</span>
            <strong>No public API calls</strong>
            <p>Weather, map, label, and other public adapters are blocked before a request is made. Local packs and cached evidence remain available.</p>
          </article>
          <article>
            <span>Online mode</span>
            <strong>Minimum query, traced</strong>
            <p>Online source checks may send coordinates, map bounds, or a field boundary when an adapter needs them. Answer-time checks retain source and status receipts; map browsing also requests imagery and regional layers.</p>
          </article>
          <article>
            <span>Export and backup</span>
            <strong>User initiated</strong>
            <p>Archives are written only when you download them and never uploaded automatically.</p>
          </article>
        </div>
      </section>
      <section className="privacy-boundary" aria-labelledby="workspace-backup-heading">
        <h2 id="workspace-backup-heading">Workspace backup &amp; restore</h2>
        <p>
          Download a verified zip backup of your complete local workspace (SQLite database and imported field artifacts),
          or restore a previous backup archive on this machine.
        </p>
        <div className="privacy-backup-actions">
          <button
            type="button"
            className="manifest-link"
            disabled={backingUp || restoring}
            onClick={() => void downloadBackup()}
          >
            <Download size={16} aria-hidden="true" />
            {backingUp ? 'Preparing backup…' : 'Download backup (.zip)'}
          </button>
          <label className="privacy-restore-picker">
            <Upload size={16} aria-hidden="true" />
            <span>Restore from backup (.zip)</span>
            <input
              type="file"
              aria-label="Restore from backup (.zip)"
              accept=".zip,application/zip"
              disabled={backingUp || restoring}
              onChange={(event) => {
                const file = event.target.files?.[0] || null
                event.currentTarget.value = ''
                if (file) {
                  setBackupError('')
                  setBackupStatus('')
                  setRestoreReceipt(null)
                  setPendingRestoreFile(file)
                }
              }}
            />
          </label>
        </div>
        {backupStatus ? <p className="privacy-status" role="status">{backupStatus}</p> : null}
        {backupError ? <p className="privacy-error" role="alert">{backupError}</p> : null}
        {restoreReceipt ? (
          <div className="privacy-restore-receipt" role="status">
            <strong>Workspace restored{restoreReceipt.backupId ? ` · ${restoreReceipt.backupId}` : ''}</strong>
            {restoreReceipt.counts.length ? (
              <ul>
                {restoreReceipt.counts.map((item) => (
                  <li key={item.label}>{item.label}: {item.value.toLocaleString()}</li>
                ))}
              </ul>
            ) : (
              <p>Your local workspace database and artifacts were restored.</p>
            )}
            <button
              type="button"
              className="secondary-button"
              onClick={() => {
                if (reloadTimerRef.current !== null) window.clearTimeout(reloadTimerRef.current)
                window.location.reload()
              }}
            >
              <RotateCcw size={15} aria-hidden="true" /> Reload workspace now
            </button>
          </div>
        ) : null}

        <div className="privacy-secondary-export">
          <h3>Export workspace JSON</h3>
          <p>Download a lightweight JSON copy of your workspace records for inspection.</p>
          <button type="button" className="secondary-button" disabled={exporting} onClick={() => void exportWorkspace()}>
            {exporting ? 'Preparing workspace JSON…' : 'Export workspace JSON'}
          </button>
          {exportStatus ? <p role="status">{exportStatus}</p> : null}
        </div>
      </section>

      {pendingRestoreFile ? (
        <WorkspaceDialog
          title="Restore workspace from backup?"
          onClose={() => { if (!restoring) setPendingRestoreFile(null) }}
        >
          <div className="dialog-body restore-dialog-body">
            <p className="restore-dialog-warning">
              Restoring <strong>{pendingRestoreFile.name}</strong> will replace your current local farms, fields,
              records, imported tables, and conversations with the contents of this backup archive. Download a fresh
              backup first if you want to keep your current workspace.
            </p>
            <div className="restore-dialog-actions">
              <button
                type="button"
                className="secondary-button"
                disabled={restoring}
                onClick={() => setPendingRestoreFile(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="restore-danger-button"
                disabled={restoring}
                onClick={() => void confirmRestore()}
              >
                {restoring ? 'Restoring backup…' : 'Replace workspace & restore'}
              </button>
            </div>
          </div>
        </WorkspaceDialog>
      ) : null}
    </div>
  )
}

function AboutPage() {
  return (
    <div className="about-page">
      <section>
        <h2>An evidence-grounded local field workspace</h2>
        <p>
          Open Agronomy Agent helps organize farms, fields, records, and agronomy questions locally — retrieving
          governed evidence, surfacing uncertainty, and keeping missing measurements explicit.
        </p>
      </section>
      <section>
        <h2>Safety boundary</h2>
        <p>
          This is decision support. It does not replace a local agronomist, current product labels, legal
          authority, crop insurance requirements, or region-specific recommendation systems.
        </p>
      </section>
    </div>
  )
}

export default function OpenAgronomyInfoPages({ page }: { page: 'privacy' | 'about' }) {
  return page === 'privacy' ? <PrivacyPage /> : <AboutPage />
}
