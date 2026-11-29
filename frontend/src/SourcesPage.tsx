import { Suspense, useEffect, useState } from 'react'
import { ArrowUpRight, Database } from 'lucide-react'
import { apiGet } from './api'
import { CapabilityReadinessStatus } from './CapabilityReadinessStatus'
import { CredentialPreflightPanel, PublicAdapterReadinessPanel } from './EvidencePage'
import { recoverableLazy as lazy } from './WorkspaceSectionBoundary'
import {
  fallbackAdapterReadiness,
  readableLabel,
  type ConfigResponse,
  type PublicAdapterReadiness,
} from './agronomyAppTypes'
import type { PrivateKnowledgeInspection } from './PrivateKnowledgePanel'

const PrivateKnowledgePanel = lazy(() => import('./PrivateKnowledgePanel'), 'Private references')
const CanadianKnowledgeCoveragePanel = lazy(() => import('./CanadianKnowledgeCoveragePanel'), 'Public knowledge')

export function SourcesPage({
  privateKnowledge,
  onPrivateKnowledgeAdded,
  onClearPrivateKnowledge,
}: {
  privateKnowledge: PrivateKnowledgeInspection[]
  onPrivateKnowledgeAdded: (inspection: PrivateKnowledgeInspection) => void
  onClearPrivateKnowledge: () => void
}) {
  const [dataTab, setDataTab] = useState<'references' | 'coverage' | 'connections'>('references')
  const [adapterReadiness, setAdapterReadiness] = useState<PublicAdapterReadiness>(fallbackAdapterReadiness)
  const [sourceStatus, setSourceStatus] = useState('Loading adapters')
  const [packageStatus, setPackageStatus] = useState('Update status unavailable')

  useEffect(() => {
    if (dataTab !== 'connections') return
    let active = true
    apiGet<PublicAdapterReadiness>('/api/tools/public-adapter-readiness')
      .then((readiness) => {
        if (active) {
          setAdapterReadiness(readiness)
          setSourceStatus(
            `${readiness.summary.ready_count || 0}/${readiness.summary.adapter_count || 0} source adapters configured`,
          )
        }
      })
      .catch(() => {
        if (active) {
          setAdapterReadiness(fallbackAdapterReadiness)
          setSourceStatus('Source adapter evidence unavailable')
        }
      })
    apiGet<ConfigResponse>('/api/configs')
      .then(({ knowledge_update: update }) => {
        if (active) {
          setPackageStatus(
            update?.status === 'active'
              ? `${update.package_id || 'Knowledge'} · seq ${update.release_sequence || '?'} · until ${update.expires_at?.slice(0, 10) || '?'}${
                update.signature_mode === 'threshold_policy'
                  ? ` · ${update.trust_policy_threshold || '?'}-signature policy`
                  : update.signature_mode === 'legacy_single_key'
                    ? ' · legacy single-key'
                    : ''
              }`
              : `Update ${readableLabel(update?.status || 'not configured')}`,
          )
        }
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [dataTab])

  return (
    <div className="sources-page">
      <div className="field-detail-tabs" role="group" aria-label="Data views">
        {(['references', 'coverage', 'connections'] as const).map(tab => (
          <button type="button" key={tab} aria-pressed={dataTab === tab} onClick={() => setDataTab(tab)}>
            {tab === 'references' ? 'My references' : tab === 'coverage' ? 'Public knowledge' : 'Connections'}
          </button>
        ))}
      </div>
      {dataTab === 'coverage' ? (
        <Suspense fallback={<section className="canadian-knowledge-coverage">Loading governed Canadian knowledge...</section>}>
          <CanadianKnowledgeCoveragePanel />
        </Suspense>
      ) : null}
      {dataTab === 'references' ? (
        <Suspense fallback={<section className="source-private-knowledge">Loading private references...</section>}>
          <PrivateKnowledgePanel
            privateKnowledge={privateKnowledge}
            onAdded={onPrivateKnowledgeAdded}
            onClear={onClearPrivateKnowledge}
          />
        </Suspense>
      ) : null}
      {dataTab === 'references' ? (
        <section className="data-next-step">
          <Database size={22} />
          <div>
            <h3>Build on your own knowledge.</h3>
            <p>For a lasting shared corpus, the ingestion tools preserve source rights, versioned data, and retrieval policy.</p>
            <a href="https://tknecht4.github.io/open_agronomy_agent/knowledge-and-data/" target="_blank" rel="noreferrer">
              Explore governed data ingestion <ArrowUpRight size={13} />
            </a>
          </div>
        </section>
      ) : null}
      {dataTab === 'connections' ? (
        <>
          <section className="source-coverage-hero">
            <h2>Private and public sources</h2>
            <div className="benchmark-status">
              <span>{sourceStatus}</span>
              <span>{packageStatus}</span>
              <CapabilityReadinessStatus />
            </div>
          </section>
          <details className="workspace-disclosure source-diagnostics">
            <summary>Connection &amp; adapter diagnostics</summary>
            <PublicAdapterReadinessPanel readiness={adapterReadiness} compact />
            <CredentialPreflightPanel readiness={adapterReadiness} />
            <p className="source-boundary-panel">{adapterReadiness.boundary}</p>
          </details>
        </>
      ) : null}
    </div>
  )
}

export default SourcesPage
