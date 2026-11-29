import { Suspense, useEffect, useState } from 'react'
import { ArrowUpRight, Database } from 'lucide-react'
import './SourcesPage.css'
import { CredentialPreflightPanel, PublicAdapterReadinessPanel } from './AdapterReadinessPanel'
import { apiGet } from './api'
import { CapabilityReadinessStatus } from './CapabilityReadinessStatus'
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

export type SourcesTab = 'references' | 'coverage' | 'packs' | 'connections'

const SOURCES_TABS: readonly SourcesTab[] = ['references', 'coverage', 'packs', 'connections']

export const sourcesTabFromHash = (hash: string): SourcesTab => {
  const [, query = ''] = hash.replace(/^#\/?/, '').split('?')
  const tab = new URLSearchParams(query).get('tab')
  return SOURCES_TABS.includes(tab as SourcesTab) ? (tab as SourcesTab) : 'references'
}

export function SourcesPage({
  privateKnowledge,
  onPrivateKnowledgeAdded,
  onClearPrivateKnowledge,
}: {
  privateKnowledge: PrivateKnowledgeInspection[]
  onPrivateKnowledgeAdded: (inspection: PrivateKnowledgeInspection) => void
  onClearPrivateKnowledge: () => void
}) {
  const [dataTab, setDataTab] = useState<SourcesTab>(() =>
    typeof window === 'undefined' ? 'references' : sourcesTabFromHash(window.location.hash),
  )
  const [adapterReadiness, setAdapterReadiness] = useState<PublicAdapterReadiness>(fallbackAdapterReadiness)
  const [sourceStatus, setSourceStatus] = useState('Loading adapters')
  const [packageStatus, setPackageStatus] = useState('Update status unavailable')

  useEffect(() => {
    if (typeof window === 'undefined') return
    const syncTabFromHash = () => {
      if (window.location.hash.replace(/^#\/?/, '').split(/[?/&]/)[0] === 'sources') {
        setDataTab(sourcesTabFromHash(window.location.hash))
      }
    }
    window.addEventListener('hashchange', syncTabFromHash)
    window.addEventListener('popstate', syncTabFromHash)
    return () => {
      window.removeEventListener('hashchange', syncTabFromHash)
      window.removeEventListener('popstate', syncTabFromHash)
    }
  }, [])

  const selectTab = (tab: SourcesTab) => {
    setDataTab(tab)
    if (typeof window === 'undefined') return
    const nextHash = tab === 'references' ? '#sources' : `#sources?tab=${tab}`
    if (window.location.hash !== nextHash) {
      window.history.replaceState(null, '', nextHash)
    }
  }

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
        {SOURCES_TABS.map(tab => (
          <button type="button" key={tab} aria-pressed={dataTab === tab} onClick={() => selectTab(tab)}>
            {tab === 'references'
              ? 'My references'
              : tab === 'coverage'
                ? 'Public knowledge'
                : tab === 'packs'
                  ? 'Map data packs'
                  : 'Connections'}
          </button>
        ))}
      </div>
      {dataTab === 'coverage' ? (
        <Suspense fallback={<section className="canadian-knowledge-coverage">Loading governed Canadian knowledge...</section>}>
          <CanadianKnowledgeCoveragePanel />
        </Suspense>
      ) : null}
      {dataTab === 'packs' ? (
        /* Integration hookup for spatial-packs (replace placeholder below once SpatialPacksPanel.tsx lands):
           1. const SpatialPacksPanel = lazy(() => import('./SpatialPacksPanel'), 'Map data packs')
           2. <Suspense fallback={<section className="spatial-packs-slot">Loading map data packs…</section>}>
           3.   <SpatialPacksPanel />
              </Suspense>
        */
        <section className="spatial-packs-slot" aria-label="Map data packs">
          <h2>Map data packs</h2>
          <p>Installable offline soil and boundary packs are managed here once the spatial packs panel is wired.</p>
        </section>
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
