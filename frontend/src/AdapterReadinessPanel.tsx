import {
  readableLabel,
  type PublicAdapterReadiness,
  type PublicAdapterReadinessItem,
  type PublicAdapterSmokeCheck,
} from './agronomyAppTypes'

const adapterReadinessTone = (status: string): 'ok' | 'attention' | 'unavailable' => {
  if (status === 'ready') return 'ok'
  if (status === 'needs_key' || status === 'monitor') return 'attention'
  return 'unavailable'
}

const smokeReadinessTone = (status?: string): 'ok' | 'attention' | 'unavailable' => {
  if (status === 'passed') return 'ok'
  if (status === 'missing' || status === 'not_required' || !status) return 'attention'
  return 'unavailable'
}

const adapterPanelTone = (adapter: PublicAdapterReadinessItem): 'ok' | 'attention' | 'unavailable' => {
  const baseTone = adapterReadinessTone(adapter.status)
  const smokeTone = smokeReadinessTone(adapter.smoke_status)
  if (smokeTone === 'unavailable') return 'unavailable'
  if (smokeTone === 'attention' && baseTone === 'ok' && adapter.smoke_status !== 'not_required') return 'attention'
  return baseTone
}

const summarizeAdapterReadiness = (readiness: PublicAdapterReadiness): string => {
  const ready = readiness.summary.ready_count || 0
  const total = readiness.summary.adapter_count || readiness.adapters.length
  const needsKey = readiness.summary.needs_key_count || 0
  const base = needsKey ? `${ready}/${total} ready · ${needsKey} need key` : `${ready}/${total} ready`
  const smokeTotal = readiness.summary.smoke_check_count || readiness.smoke_checks?.length || 0
  const smokePassed = readiness.summary.smoke_passed_count || 0
  return smokeTotal ? `${base} · ${smokePassed}/${smokeTotal} smokes` : base
}

const formatSmokeNumber = (value: number): string => new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 }).format(value)

const smokeCheckText = (check: PublicAdapterSmokeCheck): string => {
  const parts = []
  if (check.mode) parts.push(check.mode)
  if (check.case_count !== undefined) parts.push(`${formatSmokeNumber(check.case_count)} cases`)
  if (check.failure_count) parts.push(`${formatSmokeNumber(check.failure_count)} failures`)
  if (check.artifact_path) parts.push(check.artifact_path)
  return parts.join(' · ')
}

export function PublicAdapterReadinessPanel({ readiness, compact = false }: { readiness: PublicAdapterReadiness; compact?: boolean }) {
  const visibleAdapters = compact
    ? readiness.adapters
      .filter((adapter) => adapter.credential_required || adapter.status !== 'ready' || adapter.smoke_status === 'failed' || adapter.smoke_status === 'missing')
      .slice(0, 4)
    : readiness.adapters
  return (
    <section className="adapter-readiness-panel">
      <div className="adapter-readiness-header">
        <div>
          <span>Public source readiness</span>
          <strong>{summarizeAdapterReadiness(readiness)}</strong>
        </div>
        {readiness.generated_at ? <small>{new Date(readiness.generated_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</small> : null}
      </div>
      {visibleAdapters.length ? (
        <div className="adapter-readiness-list">
          {visibleAdapters.map((adapter) => {
            const tone = adapterPanelTone(adapter)
            const neededKey = adapter.status === 'needs_key' && adapter.required_env_vars?.length
              ? `Set ${adapter.required_env_vars.slice(0, 2).join(' or ')}`
              : adapter.demo_impact || adapter.trigger || 'Ready for source-context checks.'
            return (
              <article key={adapter.id} className={`adapter-readiness-item status-${tone}`}>
                <div>
                  <strong>{adapter.label}</strong>
                  <span>{adapter.provider}</span>
                </div>
                <small className={`source-status ${tone}`}>{adapter.status_label || adapter.status.replace(/_/g, ' ')}</small>
                <p>{neededKey}</p>
                {adapter.smoke_checks?.length ? (
                  <div className="adapter-smoke-checks">
                    {adapter.smoke_checks.map((check) => {
                      const smokeTone = smokeReadinessTone(check.status)
                      return (
                        <p key={check.id || check.label || check.artifact_path}>
                          <small className={`source-status ${smokeTone}`}>{check.status_label || check.status || 'smoke status'}</small>
                          <span>{smokeCheckText(check)}</span>
                        </p>
                      )
                    })}
                  </div>
                ) : null}
                {!compact && adapter.boundary ? <p className="adapter-readiness-boundary">{adapter.boundary}</p> : null}
              </article>
            )
          })}
        </div>
      ) : (
        <p>{readiness.boundary || 'Adapter readiness loads from the local API.'}</p>
      )}
      {compact ? <small>{readiness.boundary}</small> : null}
    </section>
  )
}

export function CredentialPreflightPanel({ readiness }: { readiness: PublicAdapterReadiness }) {
  const keyGatedAdapters = readiness.adapters.filter((adapter) => adapter.credential_required)
  const missingAdapters = keyGatedAdapters.filter((adapter) => adapter.status === 'needs_key')
  const readyAdapters = keyGatedAdapters.length - missingAdapters.length
  return (
    <section className={`credential-preflight-panel status-${missingAdapters.length ? 'attention' : 'ok'}`}>
      <div className="credential-preflight-header">
        <div>
          <span>Credential preflight</span>
          <strong>
            {keyGatedAdapters.length
              ? `${readyAdapters}/${keyGatedAdapters.length} key-gated adapters configured`
              : 'No key-gated adapters reported'}
          </strong>
        </div>
        <small>Variable names only. Secret values are never shown.</small>
      </div>
      <div className="credential-preflight-list">
        {keyGatedAdapters.map((adapter) => (
          <article key={adapter.id} className={`status-${adapter.status === 'needs_key' ? 'attention' : 'ok'}`}>
            <div>
              <strong>{adapter.label}</strong>
              <span className={`source-status ${adapter.status === 'needs_key' ? 'attention' : 'ok'}`}>
                {adapter.status_label || readableLabel(adapter.status)}
              </span>
            </div>
            <p>{adapter.demo_impact || adapter.trigger || 'Required for live public-source coverage.'}</p>
            {adapter.required_env_vars?.length ? (
              <code>Set one: {adapter.required_env_vars.join(' or ')}</code>
            ) : null}
          </article>
        ))}
        {!keyGatedAdapters.length ? (
          <article className="status-attention">
            <div>
              <strong>Adapter readiness unavailable</strong>
              <span className="source-status attention">review</span>
            </div>
            <p>Load the local API before making live-source credential claims.</p>
          </article>
        ) : null}
      </div>
      <div className="credential-command-list">
        <span>After setting credentials in the local shell or container, run:</span>
        <code>PYTHONPATH=src:. python scripts/smoke_keyed_public_adapters.py --live</code>
        <code>curl -s http://127.0.0.1:8001/api/tools/public-adapter-readiness</code>
      </div>
    </section>
  )
}
