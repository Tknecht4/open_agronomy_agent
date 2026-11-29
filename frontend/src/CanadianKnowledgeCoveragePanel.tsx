import { useEffect, useState } from 'react'

import { apiGet } from './api'
import './CanadianKnowledgeCoveragePanel.css'

type InstalledCorpus = {
  id: string
  label?: string
  name?: string
  jurisdiction?: string
  jurisdictions?: string[]
  row_count?: number
  document_count?: number
  status?: string
}

type InstalledKnowledgeGraph = {
  id: string
  label?: string
  name?: string
  node_count?: number
  edge_count?: number
  status?: string
}

type LegacyProvince = {
  province: string
  coverage_label: string
}

type KnowledgeCoveragePayload = {
  available?: boolean
  status?: string
  store_id?: string
  total_documents?: number
  corpora?: InstalledCorpus[]
  knowledge_graphs?: InstalledKnowledgeGraph[]
  summary?: {
    governed_local_rows?: number
    governed_local_sources?: number
    province_count?: number
    regional_context_provinces?: number
  }
  provinces?: LegacyProvince[]
  boundary?: string
}

const corpusName = (item: InstalledCorpus): string =>
  item.label?.trim() || item.name?.trim() || item.id.replace(/[_-]+/g, ' ')

const corpusJurisdiction = (item: InstalledCorpus): string => {
  if (item.jurisdiction?.trim()) return item.jurisdiction.trim()
  if (Array.isArray(item.jurisdictions) && item.jurisdictions.length) {
    return item.jurisdictions.filter(Boolean).join(', ')
  }
  return ''
}

const corpusCount = (item: InstalledCorpus): number | null => {
  if (typeof item.document_count === 'number' && Number.isFinite(item.document_count)) return item.document_count
  if (typeof item.row_count === 'number' && Number.isFinite(item.row_count)) return item.row_count
  return null
}

const statusLabel = (status?: string): string => {
  if (!status || status === 'ready' || status === 'installed' || status === 'active') return 'Installed'
  if (status === 'missing' || status === 'not_installed') return 'Not installed'
  return status.replace(/[_-]+/g, ' ')
}

export default function CanadianKnowledgeCoveragePanel() {
  const [coverage, setCoverage] = useState<KnowledgeCoveragePayload | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)

  useEffect(() => {
    let active = true
    apiGet<KnowledgeCoveragePayload>('/api/knowledge/coverage')
      .then((result) => {
        if (active) {
          setCoverage(result)
          setLoadFailed(false)
        }
      })
      .catch(() => {
        if (active) {
          setCoverage(null)
          setLoadFailed(true)
        }
      })
    return () => {
      active = false
    }
  }, [])

  if (!coverage && !loadFailed) {
    return <section className="canadian-knowledge-coverage" role="status">Loading installed reference library…</section>
  }

  const corpora = Array.isArray(coverage?.corpora) ? coverage.corpora : []
  const graphs = Array.isArray(coverage?.knowledge_graphs) ? coverage.knowledge_graphs : []
  const legacyProvinces = Array.isArray(coverage?.provinces) ? coverage.provinces : []
  const hasSlimData = corpora.length > 0 || graphs.length > 0 || typeof coverage?.total_documents === 'number'
  const isAvailable = !loadFailed && Boolean(
    coverage && (coverage.status === 'ready' || coverage.available === true || hasSlimData),
  )

  const totalDocuments = typeof coverage?.total_documents === 'number' && Number.isFinite(coverage.total_documents)
    ? coverage.total_documents
    : corpora.length
      ? corpora.reduce((sum, item) => sum + (corpusCount(item) || 0), 0)
      : coverage?.summary?.governed_local_rows ?? null

  const corpusTotal = corpora.length || coverage?.summary?.governed_local_sources || 0
  const graphTotal = graphs.length

  return (
    <section className="canadian-knowledge-coverage" aria-labelledby="installed-knowledge-heading">
      <div className="canadian-knowledge-heading">
        <div>
          <div className="panel-kicker">Offline reference library</div>
          <h2 id="installed-knowledge-heading">Installed public knowledge</h2>
        </div>
        <span className={isAvailable ? 'knowledge-status-ready' : 'knowledge-status-unavailable'}>
          {isAvailable ? 'Ready locally' : 'Unavailable'}
        </span>
      </div>

      {!isAvailable ? (
        <p className="knowledge-coverage-error" role="status">
          Offline reference library details could not be loaded from the local server.
        </p>
      ) : (
        <>
          <div className="knowledge-coverage-summary">
            {totalDocuments !== null ? (
              <article>
                <strong>{totalDocuments.toLocaleString()}</strong>
                <span>indexed reference passages</span>
              </article>
            ) : null}
            <article>
              <strong>{corpusTotal.toLocaleString()}</strong>
              <span>{corpusTotal === 1 ? 'reference corpus' : 'reference corpora'}</span>
            </article>
            {graphTotal > 0 ? (
              <article>
                <strong>{graphTotal.toLocaleString()}</strong>
                <span>{graphTotal === 1 ? 'knowledge graph' : 'knowledge graphs'}</span>
              </article>
            ) : null}
          </div>

          {corpora.length > 0 ? (
            <div className="knowledge-section">
              <h3>Reference corpora</h3>
              <div className="knowledge-item-grid">
                {corpora.map((item) => {
                  const jurisdiction = corpusJurisdiction(item)
                  const count = corpusCount(item)
                  return (
                    <article key={item.id} className="knowledge-item-card">
                      <div>
                        <strong>{corpusName(item)}</strong>
                        {jurisdiction ? <small>{jurisdiction}</small> : null}
                      </div>
                      <div className="knowledge-item-meta">
                        {count !== null ? <span>{count.toLocaleString()} documents</span> : null}
                        <span className="knowledge-item-pill">{statusLabel(item.status)}</span>
                      </div>
                    </article>
                  )
                })}
              </div>
            </div>
          ) : legacyProvinces.length > 0 ? (
            <div className="knowledge-section">
              <h3>Regional coverage</h3>
              <div className="knowledge-item-grid">
                {legacyProvinces.map((province) => (
                  <article key={province.province} className="knowledge-item-card">
                    <strong>{province.province}</strong>
                    <span className="knowledge-item-pill">{province.coverage_label}</span>
                  </article>
                ))}
              </div>
            </div>
          ) : null}

          {graphs.length > 0 ? (
            <div className="knowledge-section">
              <h3>Knowledge graphs</h3>
              <div className="knowledge-item-grid">
                {graphs.map((graph) => (
                  <article key={graph.id} className="knowledge-item-card">
                    <div>
                      <strong>{graph.label?.trim() || graph.name?.trim() || graph.id.replace(/[_-]+/g, ' ')}</strong>
                      <small>
                        {[
                          typeof graph.node_count === 'number' ? `${graph.node_count.toLocaleString()} nodes` : '',
                          typeof graph.edge_count === 'number' ? `${graph.edge_count.toLocaleString()} edges` : '',
                        ].filter(Boolean).join(' · ') || 'Local agronomy graph'}
                      </small>
                    </div>
                    <span className="knowledge-item-pill">{statusLabel(graph.status)}</span>
                  </article>
                ))}
              </div>
            </div>
          ) : null}
        </>
      )}

      <p className="knowledge-coverage-note">
        Reference corpora and knowledge graphs are stored locally for offline retrieval.
      </p>
    </section>
  )
}
