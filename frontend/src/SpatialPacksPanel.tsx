import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  HardDrive,
  Layers,
  Loader2,
  ShieldCheck,
  Trash2,
  WifiOff,
} from 'lucide-react'
import { apiDelete, apiGet, apiPost } from './api'
import { readableError } from './farmTypes'
import './SpatialPacksPanel.css'

export const MAP_CATALOG_CHANGED_EVENT = 'open-agronomy:map-catalog-changed'

export type SpatialPackStatus =
  | 'installed'
  | 'not_installed'
  | 'installing'
  | 'integrity_failed'
  | 'failed'

export type SpatialPackLayer = {
  id: string
  label: string
  source_id: string
  status: 'installed' | 'not_installed' | 'integrity_failed' | string
}

export type SpatialPackJob = {
  stage: string
  message: string
  started_at: string | null
  finished_at: string | null
  error: string | null
}

export type SpatialPackItem = {
  profile_id: string
  label: string
  description: string
  boundary?: string
  layers: SpatialPackLayer[]
  required_disk_mb: number
  estimated_download_mb?: number | null
  estimated_installed_mb?: number | null
  status: SpatialPackStatus
  installed_path: string | null
  verified_at: string | null
  managed: boolean
  errors?: string[]
  job: SpatialPackJob | null
}

export type SpatialPackCatalogResponse = {
  schema_version: string
  network_mode: 'online' | 'offline' | string
  install_allowed: boolean
  storage_location: string
  packs: SpatialPackItem[]
}

export type SpatialPackVerifyResponse = {
  profile_id: string
  status: SpatialPackStatus
  verified: boolean
  verified_at: string | null
  errors: string[]
  pack: SpatialPackItem
}

export type SpatialPacksPanelProps = {
  pollIntervalMs?: number
  onCatalogChanged?: () => void
}

function formatStageLabel(stage: string): string {
  const normalized = stage.trim().toLowerCase()
  switch (normalized) {
    case 'queued':
      return 'Queued'
    case 'downloading':
      return 'Downloading source files'
    case 'extracting':
      return 'Extracting files'
    case 'building':
    case 'indexing':
      return 'Building local map index'
    case 'verifying':
      return 'Verifying checksums'
    case 'installing':
      return 'Installing pack'
    case 'completed':
      return 'Install complete'
    case 'failed':
      return 'Install failed'
    default: {
      const cleaned = stage.replace(/[_-]+/g, ' ').trim()
      return cleaned ? `${cleaned.charAt(0).toUpperCase()}${cleaned.slice(1)}` : 'Installing'
    }
  }
}

function formatDiskMb(mb: number | null | undefined): string {
  if (mb == null || mb <= 0) return 'Not reported'
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`
  return `${Math.round(mb)} MB`
}

function formatVerifiedDate(iso: string | null): string | null {
  if (!iso) return null
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  return parsed.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function statusBadgeLabel(status: SpatialPackStatus): string {
  switch (status) {
    case 'installed':
      return 'Installed'
    case 'installing':
      return 'Installing…'
    case 'integrity_failed':
      return 'Integrity issue'
    case 'failed':
      return 'Install failed'
    default:
      return 'Not installed'
  }
}

export function SpatialPacksPanel({
  pollIntervalMs = 2000,
  onCatalogChanged,
}: SpatialPacksPanelProps) {
  const [catalog, setCatalog] = useState<SpatialPackCatalogResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [actionError, setActionError] = useState('')
  const [busyPackId, setBusyPackId] = useState<string | null>(null)
  const [verifyNotice, setVerifyNotice] = useState<Record<string, { ok: boolean; message: string }>>({})
  const previousStatusesRef = useRef<Record<string, SpatialPackStatus>>({})

  const notifyCatalogChanged = useCallback(() => {
    window.dispatchEvent(new CustomEvent(MAP_CATALOG_CHANGED_EVENT))
    onCatalogChanged?.()
  }, [onCatalogChanged])

  const applyCatalog = useCallback(
    (next: SpatialPackCatalogResponse) => {
      const previous = previousStatusesRef.current
      let completedInstall = false
      const updatedStatuses: Record<string, SpatialPackStatus> = {}
      for (const pack of next.packs) {
        updatedStatuses[pack.profile_id] = pack.status
        if (previous[pack.profile_id] === 'installing' && pack.status === 'installed') {
          completedInstall = true
        }
      }
      previousStatusesRef.current = updatedStatuses
      setCatalog(next)
      if (completedInstall) {
        notifyCatalogChanged()
      }
    },
    [notifyCatalogChanged],
  )

  const refreshCatalog = useCallback(async () => {
    try {
      const data = await apiGet<SpatialPackCatalogResponse>('/api/geo/packs')
      setLoadError('')
      applyCatalog(data)
    } catch (cause) {
      setLoadError(readableError(cause))
    } finally {
      setLoading(false)
    }
  }, [applyCatalog])

  useEffect(() => {
    void refreshCatalog()
  }, [refreshCatalog])

  const hasInstalling = Boolean(catalog?.packs.some((pack) => pack.status === 'installing'))

  useEffect(() => {
    if (!hasInstalling) return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      try {
        const data = await apiGet<SpatialPackCatalogResponse>('/api/geo/packs')
        if (active) {
          setLoadError('')
          applyCatalog(data)
        }
      } catch {
        // Keep displaying the last known progress while reconnecting.
      }
      if (active) {
        timer = setTimeout(() => {
          void poll()
        }, pollIntervalMs)
      }
    }
    timer = setTimeout(() => {
      void poll()
    }, pollIntervalMs)
    return () => {
      active = false
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [hasInstalling, pollIntervalMs, applyCatalog])

  const handleInstall = async (profileId: string) => {
    setActionError('')
    setVerifyNotice((current) => {
      const next = { ...current }
      delete next[profileId]
      return next
    })
    setBusyPackId(profileId)
    try {
      previousStatusesRef.current = {
        ...previousStatusesRef.current,
        [profileId]: 'installing',
      }
      await apiPost(`/api/geo/packs/${encodeURIComponent(profileId)}/install`, {})
      await refreshCatalog()
    } catch (cause) {
      setActionError(readableError(cause))
    } finally {
      setBusyPackId(null)
    }
  }

  const handleVerify = async (profileId: string) => {
    setActionError('')
    setBusyPackId(profileId)
    try {
      const before = previousStatusesRef.current[profileId]
      const result = await apiPost<SpatialPackVerifyResponse>(
        `/api/geo/packs/${encodeURIComponent(profileId)}/verify`,
        {},
      )
      setVerifyNotice((current) => ({
        ...current,
        [profileId]: {
          ok: result.verified,
          message: result.verified
            ? 'Verified against pinned source and pack checksums.'
            : result.errors[0] || 'Pack verification failed.',
        },
      }))
      await refreshCatalog()
      if (before && before !== result.status) {
        notifyCatalogChanged()
      }
    } catch (cause) {
      setActionError(readableError(cause))
    } finally {
      setBusyPackId(null)
    }
  }

  const handleRemove = async (profileId: string) => {
    setActionError('')
    setVerifyNotice((current) => {
      const next = { ...current }
      delete next[profileId]
      return next
    })
    setBusyPackId(profileId)
    try {
      await apiDelete(`/api/geo/packs/${encodeURIComponent(profileId)}`)
      await refreshCatalog()
      notifyCatalogChanged()
    } catch (cause) {
      setActionError(readableError(cause))
    } finally {
      setBusyPackId(null)
    }
  }

  const isOffline = catalog ? catalog.network_mode === 'offline' || !catalog.install_allowed : false

  return (
    <section
      className="spatial-packs-panel"
      aria-label="Offline map data packs"
    >
      <header className="spatial-packs-header">
        <div>
          <div className="panel-kicker">Offline map data packs</div>
          <h2>Install durable regional map layers</h2>
          <p className="spatial-packs-storage-notice">
            <HardDrive size={15} aria-hidden="true" />
            <span>
              Installed once in your local app data folder — persists across updates and cache cleanups.
              {catalog?.storage_location ? (
                <code className="spatial-packs-path">{catalog.storage_location}</code>
              ) : null}
            </span>
          </p>
        </div>
        {catalog ? (
          <span className="spatial-packs-summary-pill">
            {catalog.packs.filter((pack) => pack.status === 'installed').length}/{catalog.packs.length} installed
          </span>
        ) : null}
      </header>

      {isOffline ? (
        <div className="spatial-packs-offline-notice" role="status">
          <WifiOff size={16} aria-hidden="true" />
          <span>
            Offline mode is active. Installed packs remain ready and verifiable locally; switch to online mode to
            download new packs.
          </span>
        </div>
      ) : null}

      {loadError ? (
        <div className="spatial-packs-alert" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{loadError}</span>
        </div>
      ) : null}

      {actionError ? (
        <div className="spatial-packs-alert" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{actionError}</span>
        </div>
      ) : null}

      {loading && !catalog ? (
        <p className="spatial-packs-loading" role="status">
          <Loader2 size={16} className="spatial-packs-spin" aria-hidden="true" />
          <span>Checking installed spatial data packs…</span>
        </p>
      ) : null}

      {catalog ? (
        <div className="spatial-packs-list">
          {catalog.packs.map((pack) => {
            const isInstalling = pack.status === 'installing'
            const isInstalled = pack.status === 'installed'
            const isIntegrityFailed = pack.status === 'integrity_failed'
            const isFailed = pack.status === 'failed'
            const packBusy = busyPackId === pack.profile_id
            const canInstall =
              pack.managed &&
              !isOffline &&
              !isInstalling &&
              !hasInstalling &&
              !busyPackId &&
              (!isInstalled || isIntegrityFailed)
            const verifiedText = formatVerifiedDate(pack.verified_at)
            const notice = verifyNotice[pack.profile_id]

            return (
              <article
                key={pack.profile_id}
                className="spatial-pack-card"
                data-pack-id={pack.profile_id}
                data-pack-status={pack.status}
              >
                <div className="spatial-pack-card-top">
                  <div className="spatial-pack-title-block">
                    <div className="spatial-pack-title-row">
                      <h3>{pack.label}</h3>
                      <span className={`spatial-pack-badge spatial-pack-badge--${pack.status}`}>
                        {isInstalled ? <CheckCircle2 size={13} aria-hidden="true" /> : null}
                        {isInstalling ? <Loader2 size={13} className="spatial-packs-spin" aria-hidden="true" /> : null}
                        {isIntegrityFailed || isFailed ? <AlertTriangle size={13} aria-hidden="true" /> : null}
                        {statusBadgeLabel(pack.status)}
                      </span>
                      {!pack.managed ? (
                        <span className="spatial-pack-badge spatial-pack-badge--external">External override</span>
                      ) : null}
                    </div>
                    <p className="spatial-pack-description">{pack.description}</p>
                  </div>

                  <div className="spatial-pack-actions">
                    {!isInstalled ? (
                      <button
                        type="button"
                        className="spatial-pack-btn spatial-pack-btn--primary"
                        disabled={!canInstall}
                        onClick={() => void handleInstall(pack.profile_id)}
                      >
                        {isInstalling || packBusy ? (
                          <Loader2 size={15} className="spatial-packs-spin" aria-hidden="true" />
                        ) : (
                          <Download size={15} aria-hidden="true" />
                        )}
                        {isInstalling
                          ? 'Installing…'
                          : isFailed || isIntegrityFailed
                            ? 'Reinstall pack'
                            : 'Install pack'}
                      </button>
                    ) : null}

                    {isInstalled || isIntegrityFailed ? (
                      <button
                        type="button"
                        className="spatial-pack-btn"
                        disabled={Boolean(busyPackId) || isInstalling}
                        onClick={() => void handleVerify(pack.profile_id)}
                      >
                        <ShieldCheck size={15} aria-hidden="true" />
                        Verify
                      </button>
                    ) : null}

                    {(isInstalled || isIntegrityFailed) && pack.managed ? (
                      <button
                        type="button"
                        className="spatial-pack-btn spatial-pack-btn--danger"
                        disabled={Boolean(busyPackId) || isInstalling}
                        onClick={() => void handleRemove(pack.profile_id)}
                      >
                        <Trash2 size={15} aria-hidden="true" />
                        Remove
                      </button>
                    ) : null}
                  </div>
                </div>

                {isInstalling && pack.job ? (
                  <div className="spatial-pack-progress" role="status" aria-live="polite">
                    <Loader2 size={15} className="spatial-packs-spin" aria-hidden="true" />
                    <div>
                      <strong>{formatStageLabel(pack.job.stage)}</strong>
                      <span>{pack.job.message}</span>
                    </div>
                  </div>
                ) : null}

                {isFailed && pack.job?.error ? (
                  <p className="spatial-pack-inline-error" role="alert">
                    {pack.job.error}
                  </p>
                ) : null}

                {isIntegrityFailed && pack.errors && pack.errors.length > 0 ? (
                  <p className="spatial-pack-inline-error" role="alert">
                    {pack.errors[0]}
                  </p>
                ) : null}

                {notice ? (
                  <p
                    className={
                      notice.ok ? 'spatial-pack-verify-ok' : 'spatial-pack-inline-error'
                    }
                    role={notice.ok ? 'status' : 'alert'}
                  >
                    {notice.message}
                  </p>
                ) : null}

                <div className="spatial-pack-meta">
                  <span>
                    <HardDrive size={13} aria-hidden="true" />
                    {formatDiskMb(pack.required_disk_mb)} free required
                    {pack.estimated_download_mb ? ` · ~${formatDiskMb(pack.estimated_download_mb)} download` : ''}
                  </span>
                  {verifiedText ? <span>Verified {verifiedText}</span> : null}
                </div>

                <div className="spatial-pack-layers">
                  <span className="spatial-pack-layers-heading">
                    <Layers size={13} aria-hidden="true" />
                    Included layers ({pack.layers.length})
                  </span>
                  <ul>
                    {pack.layers.map((layer) => (
                      <li key={layer.id} data-layer-status={layer.status}>
                        <span>{layer.label}</span>
                        <small>{layer.status === 'installed' ? 'Ready' : layer.status === 'integrity_failed' ? 'Check required' : 'Not installed'}</small>
                      </li>
                    ))}
                  </ul>
                </div>
              </article>
            )
          })}
        </div>
      ) : null}
    </section>
  )
}

export default SpatialPacksPanel
