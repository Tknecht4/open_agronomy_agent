import { Suspense, useEffect, useState } from 'react'
import './SourcesPage.css'
import { PublicAdapterReadinessPanel } from './AdapterReadinessPanel'
import { apiGet } from './api'
import { recoverableLazy as lazy } from './WorkspaceSectionBoundary'
import {
  fallbackAdapterReadiness,
  type ConfigResponse,
  type PublicAdapterReadiness,
} from './agronomyAppTypes'
import type { PrivateKnowledgeInspection } from './PrivateKnowledgePanel'

const PrivateKnowledgePanel = lazy(() => import('./PrivateKnowledgePanel'), 'Private references')
const CanadianKnowledgeCoveragePanel = lazy(() => import('./CanadianKnowledgeCoveragePanel'), 'Public knowledge')
const SpatialPacksPanel = lazy(() => import('./SpatialPacksPanel'), 'Map data packs')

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
  const [connectionsState, setConnectionsState] = useState<'loading' | 'ready' | 'unavailable'>('loading')
  const [networkMode, setNetworkMode] = useState<'online' | 'offline' | 'unknown'>('unknown')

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
    setConnectionsState('loading')
    apiGet<PublicAdapterReadiness>('/api/tools/public-adapter-readiness')
      .then((readiness) => {
        if (active) {
          setAdapterReadiness(readiness)
          setConnectionsState('ready')
        }
      })
      .catch(() => {
        if (active) {
          setAdapterReadiness(fallbackAdapterReadiness)
          setConnectionsState('unavailable')
        }
      })
    apiGet<ConfigResponse>('/api/configs')
      .then(({ network }) => {
        if (active) {
          setNetworkMode(
            network?.mode === 'offline' ? 'offline' : network?.mode === 'online' ? 'online' : 'unknown',
          )
        }
      })
      .catch(() => undefined)
    return () => { active = false }
  }, [dataTab])

  const readyCount = adapterReadiness.summary.ready_count || 0
  const totalCount = adapterReadiness.summary.adapter_count || adapterReadiness.adapters.length
  const summaryLine = connectionsState === 'loading'
    ? 'Checking public data connections…'
    : connectionsState === 'unavailable'
      ? 'Could not check public data connections from the local server.'
      : networkMode === 'offline'
        ? 'Offline mode is active. Live public weather, imagery, and soil lookups are paused.'
        : totalCount > 0
          ? `${readyCount} of ${totalCount} public open-API sources ready for weather, imagery, soil, and crop-cover lookups.`
          : 'No public data connections reported.'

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
        <Suspense fallback={<section className="canadian-knowledge-coverage">Loading installed public knowledge…</section>}>
          <CanadianKnowledgeCoveragePanel />
        </Suspense>
      ) : null}
      {dataTab === 'packs' ? (
        <Suspense fallback={<section className="spatial-packs-slot">Loading map data packs…</section>}>
          <SpatialPacksPanel />
        </Suspense>
      ) : null}
      {dataTab === 'references' ? (
        <Suspense fallback={<section className="source-private-knowledge">Loading private references…</section>}>
          <PrivateKnowledgePanel
            privateKnowledge={privateKnowledge}
            onAdded={onPrivateKnowledgeAdded}
            onClear={onClearPrivateKnowledge}
          />
        </Suspense>
      ) : null}
      {dataTab === 'connections' ? (
        <>
          <section className="source-coverage-hero">
            <h2>Public data connections</h2>
            <p className="connections-summary">{summaryLine}</p>
          </section>
          <PublicAdapterReadinessPanel
            readiness={adapterReadiness}
            loading={connectionsState === 'loading'}
            unavailable={connectionsState === 'unavailable'}
            offline={networkMode === 'offline'}
          />
        </>
      ) : null}
    </div>
  )
}

export default SourcesPage
