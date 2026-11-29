import type { ReactNode } from 'react'
import './EvidencePage.css'
import { answerExecutionOrigin } from './answerExecutionOrigin'
import { answerModelLineageView } from './AnswerRendering'
import {
  decisionLabel,
  readableLabel,
  sensitivityLabel,
  type AnswerTimeKnowledgeCoverage,
  type PublicAdapterReadiness,
  type PublicAdapterReadinessItem,
  type PublicAdapterSmokeCheck,
} from './agronomyAppTypes'
import {
  buildPublicToolCard,
  buildStructuredEvidenceCard,
  summarizePublicToolCards,
  summarizeStructuredEvidenceCards,
  type PublicToolCard,
  type SourceCheckSummary,
  type TraceToolGroup,
} from './sourceCards'
import type { RetrievedDoc, StructuredEvidenceCard, ToolInvocation, Turn, TurnRoute } from './types'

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

function PublicToolSourceCard({ card }: { card: PublicToolCard }) {
  return (
    <article className={`tool-source-card status-${card.statusTone}`}>
      <div className="tool-source-title-row">
        <div>
          <strong>{card.title}</strong>
          <small>{card.provider}</small>
        </div>
        <span className={`source-status ${card.statusTone}`}>{card.statusLabel}</span>
      </div>
      {card.facts.length ? (
        <div className="tool-source-facts" aria-label={`${card.title} facts`}>
          {card.facts.slice(0, 4).map((fact) => (
            <span key={fact}>{fact}</span>
          ))}
        </div>
      ) : null}
      <p className="tool-source-boundary">{card.limitation}</p>
      {card.sourceUrl || card.sourceLabel || card.links?.length ? (
        <div className="tool-source-links">
          {card.sourceUrl ? (
            <a className="tool-source-reference" href={card.sourceUrl} target="_blank" rel="noreferrer">
              Source
            </a>
          ) : card.sourceLabel ? (
            <small className="tool-source-reference">{card.sourceLabel}</small>
          ) : null}
          {card.links?.map((link) => (
            <a key={`${link.label}-${link.url}`} className="tool-source-reference" href={link.url} target="_blank" rel="noreferrer">
              {link.label}
            </a>
          ))}
        </div>
      ) : null}
    </article>
  )
}

function PublicToolSourceList({ tools, emptyLabel = 'Select a field with a location to let the backend check public soil, crop-cover, and weather sources.' }: {
  tools: ToolInvocation[]
  emptyLabel?: string
}) {
  const cards = tools.map(buildPublicToolCard)
  return (
    <div className="tool-source-list">
      <div className="tool-source-header">
        <span>Live source checks</span>
        <strong>{summarizePublicToolCards(tools)}</strong>
      </div>
      {cards.length ? (
        cards.map((card) => <PublicToolSourceCard key={`${card.name}-${card.status}-${card.title}`} card={card} />)
      ) : (
        <p>{emptyLabel}</p>
      )}
    </div>
  )
}

function StructuredEvidenceList({ cards, label = 'Map context evidence', emptyLabel = 'No map context evidence recorded for this turn.' }: {
  cards: StructuredEvidenceCard[]
  label?: string
  emptyLabel?: string
}) {
  const displayCards = cards.map(buildStructuredEvidenceCard)
  return (
    <div className="tool-source-list structured-evidence-list">
      <div className="tool-source-header">
        <span>{label}</span>
        <strong>{summarizeStructuredEvidenceCards(cards)}</strong>
      </div>
      {displayCards.length ? (
        displayCards.map((card) => <PublicToolSourceCard key={`${card.name}-${card.status}-${card.title}`} card={card} />)
      ) : (
        <p>{emptyLabel}</p>
      )}
    </div>
  )
}

function SourceCheckSummaryPanel({ summary }: { summary: SourceCheckSummary }) {
  return (
    <div className={`source-check-summary status-${summary.tone}`} aria-label="Source check summary">
      <div className="source-check-summary-header">
        <span>Source check</span>
        <strong>{summary.label}</strong>
      </div>
      <div className="source-check-summary-grid">
        {summary.items.map((item) => (
          <div key={item.label} className={`source-check-summary-item status-${item.tone}`}>
            <span>{item.label}</span>
            <strong>{item.value}</strong>
          </div>
        ))}
      </div>
    </div>
  )
}

function TraceToolGroupPanel({ groups }: { groups: TraceToolGroup[] }) {
  return (
    <section className="trace-group-panel">
      <div className="trace-group-header">
        <span>Evidence checks</span>
        <strong>{groups.filter((group) => group.count > 0).length || 0} active</strong>
      </div>
      <div className="trace-group-list">
        {groups.map((group) => (
          <article key={group.id} className={`trace-group-card status-${group.statusTone}`}>
            <div>
              <strong>{group.label}</strong>
              <span>{group.summary}</span>
            </div>
            {group.items.length ? (
              <ul>
                {group.items.slice(0, 3).map((item) => (
                  <li key={`${group.id}-${item.name}`}>
                    <span className={`trace-evidence-label ${item.statusTone}`}>{item.label}</span>
                    <p>{item.detail}</p>
                  </li>
                ))}
              </ul>
            ) : null}
          </article>
        ))}
      </div>
    </section>
  )
}

function EvidenceMetrics({ route, docCount, graphCount, mapCount, checkCount }: {
  route: TurnRoute | null | undefined
  docCount: number
  graphCount: number
  mapCount: number
  checkCount: number
}) {
  const items: Array<[string, string, string?]> = [
    ['Question type', decisionLabel(route?.question_type), route?.question_type],
    ['Sensitivity', sensitivityLabel(route?.risk_level), route?.risk_level],
    ['Retrieved context', `${docCount} retrieved`],
    ['Graph', `${graphCount} linked`],
    ['Checks', `${checkCount} active`],
    ['Map', `${mapCount} matched`],
  ]
  return (
    <dl className="evidence-metrics" aria-label="Evidence summary">
      {items.map(([label, value, title]) => (
        <div key={label}><dt>{label}</dt><dd title={title}>{value}</dd></div>
      ))}
    </dl>
  )
}

function EvidenceDisclosure({ heading, children, open = false }: {
  heading: [string, string]
  children: ReactNode
  open?: boolean
}) {
  return (
    <details className="workspace-disclosure evidence-disclosure" open={open}>
      <summary><span>{heading[0]}</span><small>{heading[1]}</small></summary>
      <div className="evidence-disclosure-body">{children}</div>
    </details>
  )
}

function CompiledFieldContextPanel({ receipt }: { receipt: Record<string, unknown> | undefined }) {
  const mapContext = Array.isArray(receipt?.map_context) ? receipt.map_context : []
  const liveContext = Array.isArray(receipt?.live_context) ? receipt.live_context : []
  const retainedContext = Array.isArray(receipt?.retained_context) ? receipt.retained_context : []
  const imagery = receipt?.imagery_observation as Record<string, unknown> | undefined
  const imageryLocation = imagery?.support_kind === 'field_polygon' ? 'boundary' : 'saved location'
  const indices = imagery?.indices as Record<string, { mean: number | null; valid_area_m2: number }> | undefined
  const field = receipt?.field && typeof receipt.field === 'object' ? receipt.field as Record<string, unknown> : {}
  const fieldLabel = ['crop', 'region', 'jurisdiction', 'concern']
    .map((key) => (typeof field[key] === 'string' ? field[key] : ''))
    .filter(Boolean)
    .join(' · ')
  return (
    <section className="compiled-field-context" data-testid="compiled-field-context">
      <p>{fieldLabel || 'No bounded field details were supplied for this turn.'}</p>
      {imagery ? (
        <article>
          <strong>Selected satellite analysis</strong>
          <p>{String(imagery.scene_id)} · {String(imagery.acquired_at).slice(0, 10)} · {String(imagery.resolution_m)} m grid</p>
          <p>{String(imagery.support_kind).replace(/_/g, ' ')} · {imagery.geometry_status === 'historical' ? `Original ${imageryLocation}` : `Current ${imageryLocation} at answer time`}</p>
          <p>{Number(imagery.qa_clear_area_m2).toLocaleString()} of {Number(imagery.support_area_m2).toLocaleString()} m² QA-clear</p>
          <ul>
            {Object.entries(indices || {}).map(([name, index]) => (
              <li key={name}>
                {name} · {index.mean == null ? 'No valid index support' : `Mean ${index.mean} on ${index.valid_area_m2.toLocaleString()} m²`}
              </li>
            ))}
          </ul>
          <a href={`/api/imagery-jobs/${encodeURIComponent(String(imagery.job_id))}/preview.png`} target="_blank" rel="noreferrer">Open verified preview</a>
        </article>
      ) : null}
      {mapContext.map((value, index) => {
        const item = value && typeof value === 'object' ? value as Record<string, unknown> : {}
        const components = Array.isArray(item.dominant_components) ? item.dominant_components : []
        return (
          <article key={`map-${index}`}>
            <strong>{String(item.label || item.layer_id || 'Mapped context')}</strong>
            <p>{String(item.soil_summary || item.map_unit || 'Mapped prior used.')}</p>
            {components.length ? <small>{components.length} dominant mapped component{components.length === 1 ? '' : 's'} retained</small> : null}
          </article>
        )
      })}
      {[...liveContext, ...retainedContext].map((value, index) => {
        const item = value && typeof value === 'object' ? value as Record<string, unknown> : {}
        const facts = Array.isArray(item.facts) ? item.facts.map(String).filter(Boolean) : []
        const retained = index >= liveContext.length
        const fetched = typeof item.fetched_at === 'string' ? item.fetched_at.slice(0, 10) : ''
        return (
          <article key={String(item.snapshot_id || `public-${index}`)}>
            <strong>{String(item.label || item.adapter || 'Public source')}</strong>
            <p>{facts.join(' · ') || 'No usable value returned.'}</p>
            {retained ? <small>{fetched ? `Retained public check · Fetched ${fetched}` : 'Retained public check'}</small> : null}
          </article>
        )
      })}
      {typeof receipt?.boundary === 'string' ? <small>{receipt.boundary}</small> : null}
    </section>
  )
}

function knowledgeCoverageView(coverage?: AnswerTimeKnowledgeCoverage): [string, boolean] {
  const statuses = coverage?.boundaries.map((boundary) => boundary.status) || []
  if (!statuses.length) {
    return [
      coverage?.capture_status === 'captured_no_boundary'
        ? 'No Canadian boundary'
        : 'Coverage unavailable',
      false,
    ]
  }
  if (statuses.every((status) => status === 'province_specific_guidance_retrieved')) {
    return ['Provincial guidance retrieved', true]
  }
  if (statuses.every((status) => (
    status === 'province_specific_guidance_retrieved'
    || status === 'province_specific_context_retrieved'
  ))) {
    return ['Context only', false]
  }
  return ['Local guidance missing', false]
}

export function EvidencePage({
  latestTurn,
  docs,
  retrievedDocCount,
  liveToolCards,
  mapEvidenceCards,
  sourceCheckSummary,
  traceToolGroups,
  adapterReadiness,
  onCopyReport,
  onDownloadReport,
}: {
  latestTurn: Turn | null
  docs: RetrievedDoc[]
  retrievedDocCount: number
  liveToolCards: ToolInvocation[]
  mapEvidenceCards: StructuredEvidenceCard[]
  sourceCheckSummary: SourceCheckSummary
  traceToolGroups: TraceToolGroup[]
  adapterReadiness: PublicAdapterReadiness
  onCopyReport: () => void
  onDownloadReport: () => void
}) {
  const graphHits = latestTurn?.trace?.graph_hits || []
  const route = latestTurn?.trace?.route
  const activeEvidenceGroups = traceToolGroups.filter((group) => group.count > 0).length
  const knowledgeCoverage = latestTurn?.knowledge_coverage as AnswerTimeKnowledgeCoverage | undefined
  const [knowledgeCoverageLabel, knowledgeCoverageVerified] = knowledgeCoverageView(knowledgeCoverage)
  const knowledgeSourceIds = knowledgeCoverage?.boundaries.flatMap((boundary) => [
    ...(boundary.retrieved_source_ids || []),
    ...(boundary.retrieved_context_source_ids || []),
  ]) || []
  const knowledgeJurisdictions = knowledgeCoverage?.boundaries.map((boundary) => boundary.jurisdiction) || []
  const answerModelIdentity = latestTurn?.system_state?.model_identity
  const answerModelLineage = answerModelLineageView(latestTurn)
  const answerOrigin = answerExecutionOrigin(latestTurn)
  const answerReceipt = latestTurn?.answer_integrity_receipt
  const fieldLineage = latestTurn?.trace?.metadata?.field_lineage as
    | {
      field_context_id?: string
      field_snapshot_sha256?: string
      field_record_updated_at?: string
      field_history?: { chain_valid?: boolean; event_count?: number; head_sha256?: string }
      field_answer_history?: {
        total_bound_turn_count?: number
        included_turn_count?: number
        prior_model_answers_are_evidence?: boolean
      }
    }
    | undefined
  const compiledFieldContext = latestTurn?.trace?.metadata?.field_context_compiler as Record<string, unknown> | undefined
  return (
    <div className="evidence-page">
      <section className="evidence-summary">
        <h2>Context &amp; evidence for this answer</h2>
        <p>{latestTurn ? latestTurn.user_message : 'Ask a question from Questions to populate this view.'}</p>
        {latestTurn ? (
          <details className="answer-lineage-receipt" aria-label="Answer lineage">
            <summary>Technical receipt &amp; export</summary>
            <div>
              <strong>Saved answer trace</strong>
              <span className={`lineage-state ${fieldLineage?.field_snapshot_sha256 ? 'verified' : 'legacy'}`}>
                {fieldLineage?.field_snapshot_sha256 ? 'Field context hash verified' : 'Session trace'}
              </span>
            </div>
            <dl>
              <div>
                <dt>Turn</dt>
                <dd><code>{latestTurn.turn_id}</code></dd>
              </div>
              <div>
                <dt>Execution and final origin</dt>
                <dd>{answerOrigin.finalOrigin} · {answerOrigin.execution}. {answerOrigin.detail}</dd>
              </div>
              <div>
                <dt>{answerModelLineage.label}</dt>
                <dd>
                  <span>{answerModelLineage.status}</span>
                  {answerModelIdentity?.response_model_id ? ` · ${answerModelIdentity.response_model_id}` : ''}
                </dd>
              </div>
              <div>
                <dt>Configured model</dt>
                <dd>{answerModelIdentity?.configured_model_id || latestTurn.system_state?.model_id || 'Not recorded'}{answerModelIdentity?.configured_model_revision ? ` @ ${answerModelIdentity.configured_model_revision.slice(0, 12)}` : ''} · configuration does not establish execution</dd>
              </div>
              {fieldLineage?.field_snapshot_sha256 ? (
                <div>
                  <dt>Field snapshot SHA-256</dt>
                  <dd><code>{fieldLineage.field_snapshot_sha256}</code></dd>
                </div>
              ) : null}
              {fieldLineage?.field_history ? (
                <div>
                  <dt>Field record chain</dt>
                  <dd>
                    {fieldLineage.field_history.chain_valid ? 'Valid' : 'Needs review'}
                    {' · '}{fieldLineage.field_history.event_count || 0} records
                    {fieldLineage.field_history.head_sha256
                      ? ` · head ${fieldLineage.field_history.head_sha256.slice(0, 12)}`
                      : ''}
                  </dd>
                </div>
              ) : null}
              {fieldLineage?.field_answer_history ? (
                <div>
                  <dt>Prior answer context</dt>
                  <dd>
                    {fieldLineage.field_answer_history.included_turn_count || 0} reviewed/history turn
                    {fieldLineage.field_answer_history.included_turn_count === 1 ? '' : 's'} consulted
                    {' · '}prior model outputs are not evidence
                  </dd>
                </div>
              ) : null}
              <div>
                <dt>Evidence at answer time</dt>
                <dd>
                  <span className={`lineage-state ${knowledgeCoverageVerified ? 'verified' : 'legacy'}`}>
                    {knowledgeCoverageLabel}
                  </span>
                </dd>
              </div>
              {answerReceipt ? (
                <div>
                  <dt>Answer integrity receipt</dt>
                  <dd>
                    <span className={`lineage-state ${answerReceipt.status === 'verified' ? 'verified' : 'legacy'}`}>
                      {answerReceipt.status === 'verified' ? 'Content hashes verified' : readableLabel(answerReceipt.status)}
                    </span>
                    {answerReceipt.receipt_sha256 ? ` · ${answerReceipt.receipt_sha256}` : ''}
                  </dd>
                </div>
              ) : null}
              <div>
                <dt>Coverage source IDs</dt>
                <dd>
                  {knowledgeJurisdictions.length ? `${knowledgeJurisdictions.join(', ')} · ` : ''}
                  {knowledgeSourceIds.length ? `Recorded in coverage: ${knowledgeSourceIds.join(', ')}` : 'No source IDs recorded in this answer’s coverage receipt.'}
                </dd>
              </div>
            </dl>
            <div className="answer-actions" aria-label="Review export actions">
              <button type="button" onClick={onCopyReport}>Copy review report</button>
              <button type="button" onClick={onDownloadReport}>Download .md</button>
            </div>
          </details>
        ) : null}
        <EvidenceMetrics
          route={route}
          docCount={retrievedDocCount}
          graphCount={graphHits.length}
          mapCount={mapEvidenceCards.length}
          checkCount={activeEvidenceGroups}
        />
        <EvidenceDisclosure heading={['Evidence checks', `${activeEvidenceGroups} active · ${sourceCheckSummary.label}`]}>
          <TraceToolGroupPanel groups={traceToolGroups} />
          <SourceCheckSummaryPanel summary={sourceCheckSummary} />
        </EvidenceDisclosure>
      </section>
      <EvidenceDisclosure heading={['Map context', summarizeStructuredEvidenceCards(mapEvidenceCards)]}>
        <StructuredEvidenceList cards={mapEvidenceCards} emptyLabel="None." />
      </EvidenceDisclosure>
      <EvidenceDisclosure heading={['Compiled field context', compiledFieldContext?.status === 'available' ? 'source-bound values retained' : 'limited context']}>
        <CompiledFieldContextPanel receipt={compiledFieldContext} />
      </EvidenceDisclosure>
      <EvidenceDisclosure heading={['Live public sources', summarizePublicToolCards(liveToolCards)]}>
        <PublicAdapterReadinessPanel readiness={adapterReadiness} compact />
        <PublicToolSourceList tools={liveToolCards} emptyLabel="None." />
      </EvidenceDisclosure>
      <EvidenceDisclosure heading={['Retrieved context', `${retrievedDocCount} retrieved`]}>
        {retrievedDocCount > docs.length ? <p>Showing {docs.length} of {retrievedDocCount} documents.</p> : null}
        {docs.length === 0 ? <p>None yet.</p> : docs.map((doc) => (
          <article key={doc.doc_id} className="source-row">
            <span>{doc.rank}</span>
            <div>
              <strong>{doc.title}</strong>
              <p>{doc.snippet || 'No snippet available.'}</p>
              <small>
                {doc.source_type} · score {doc.score.toFixed(2)} · {doc.source || 'seed corpus'}
                {doc.retrieval_policy ? ` · ${readableLabel(doc.retrieval_policy)}` : ''}
                {doc.distribution_scope === 'local_only_not_for_redistribution' ? ' · local private' : ''}
                {doc.chunk_sha256 ? ` · #${doc.chunk_sha256.slice(0, 12)}` : ''}
              </small>
            </div>
          </article>
        ))}
      </EvidenceDisclosure>
      <EvidenceDisclosure heading={['Graph context', `${graphHits.length} linked`]}>
        {graphHits.length === 0 ? <p>None yet.</p> : graphHits.slice(0, 6).map((hit) => (
          <article key={hit.node_id}>
            <strong>{hit.name}</strong>
            <p>{hit.evidence}</p>
          </article>
        ))}
      </EvidenceDisclosure>
    </div>
  )
}

export default EvidencePage
