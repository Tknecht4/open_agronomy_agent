import {
  type PublicAdapterReadiness,
  type PublicAdapterReadinessItem,
} from './agronomyAppTypes'

const adapterTone = (adapter: PublicAdapterReadinessItem, offline: boolean): 'ok' | 'attention' | 'unavailable' => {
  if (offline) return 'attention'
  if (adapter.status === 'ready') return 'ok'
  if (adapter.status === 'needs_key' || adapter.status === 'monitor') return 'attention'
  return 'unavailable'
}

const adapterStatusText = (adapter: PublicAdapterReadinessItem, offline: boolean): string => {
  if (offline) return 'Paused offline'
  if (adapter.status === 'ready') return 'Ready'
  if (adapter.status === 'needs_key') return 'Optional key needed'
  if (adapter.status === 'monitor') return 'Limited'
  return adapter.status_label || adapter.status.replace(/_/g, ' ')
}

const adapterDescription = (adapter: PublicAdapterReadinessItem): string => {
  if (adapter.status === 'needs_key') {
    return adapter.demo_impact || 'Requires an optional provider API key in the local environment.'
  }
  return adapter.demo_impact || adapter.trigger || 'Available for field context lookups in online mode.'
}

export function PublicAdapterReadinessPanel({
  readiness,
  loading = false,
  unavailable = false,
  offline = false,
}: {
  readiness: PublicAdapterReadiness
  loading?: boolean
  unavailable?: boolean
  offline?: boolean
}) {
  const ready = readiness.summary.ready_count || 0
  const total = readiness.summary.adapter_count || readiness.adapters.length

  return (
    <section className="adapter-readiness-panel" aria-label="Public source status">
      <div className="adapter-readiness-header">
        <div>
          <span>Public open-API sources</span>
          <strong>
            {loading
              ? 'Checking…'
              : unavailable
                ? 'Unavailable'
                : offline
                  ? 'Offline mode'
                  : `${ready} of ${total} ready`}
          </strong>
        </div>
        {readiness.generated_at && !loading && !unavailable ? (
          <small>Checked {new Date(readiness.generated_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</small>
        ) : null}
      </div>

      {readiness.adapters.length ? (
        <div className="adapter-readiness-list">
          {readiness.adapters.map((adapter) => {
            const tone = adapterTone(adapter, offline)
            return (
              <article key={adapter.id} className={`adapter-readiness-item status-${tone}`}>
                <div className="adapter-readiness-item-top">
                  <div>
                    <strong>{adapter.label}</strong>
                    <span>{adapter.provider}</span>
                  </div>
                  <small className={`source-status ${tone}`}>{adapterStatusText(adapter, offline)}</small>
                </div>
                <p>{adapterDescription(adapter)}</p>
              </article>
            )
          })}
        </div>
      ) : (
        <p className="adapter-empty-state">
          {loading
            ? 'Loading public source connections from the local server…'
            : unavailable
              ? 'Start or reconnect the local server to inspect public weather, imagery, and soil connections.'
              : 'No public open-API sources are currently configured.'}
        </p>
      )}
    </section>
  )
}
