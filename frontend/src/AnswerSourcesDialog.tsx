import type { ReactNode } from 'react'
import './AnswerSourcesDialog.css'
import { answerExecutionOrigin } from './answerExecutionOrigin'
import { answerModelLineageView } from './AnswerRendering'
import {
  decisionLabel,
  publicToolCards,
  readableLabel,
  sensitivityLabel,
  type AnswerTimeKnowledgeCoverage,
} from './agronomyAppTypes'
import {
  buildPublicToolCard,
  buildSourceCheckSummary,
  buildStructuredEvidenceCard,
  buildTraceToolGroups,
  mapContextEvidenceCards,
  summarizeEvidenceChecks,
  summarizePublicToolCards,
  summarizeStructuredEvidenceCards,
  type PublicToolCard,
  type SourceCheckSummary,
  type TraceToolGroup,
} from './sourceCards'
import type { StructuredEvidenceCard, ToolInvocation, Turn, TurnRoute } from './types'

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
      {card.limitation ? <p className="tool-source-boundary">{card.limitation}</p> : null}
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

function PublicToolSourceList({ tools, emptyLabel = 'No live public source checks were recorded for this turn.' }: {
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
  const activeGroups = groups.filter((group) => group.items.length > 0)
  if (!activeGroups.length) return null
  const totalChecks = activeGroups.reduce((sum, group) => sum + group.items.length, 0)
  return (
    <section className="trace-group-panel">
      <div className="trace-group-header">
        <span>Applied checks</span>
        <strong>{totalChecks} {totalChecks === 1 ? 'check' : 'checks'}</strong>
      </div>
      <div className="trace-group-list">
        {activeGroups.map((group) => (
          <article key={group.id} className={`trace-group-card status-${group.statusTone}`}>
            <div>
              <strong>{group.label}</strong>
              <span>{group.summary}</span>
            </div>
            {group.items.length ? (
              <ul>
                {group.items.map((item) => (
                  <li key={`${group.id}-${item.name}`}>
                    <span className={`trace-evidence-label ${item.statusTone}`}>{item.label}</span>
                    {item.detail ? <p>{item.detail}</p> : null}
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

function AnswerMetrics({ route, docCount, graphCount, mapCount, checkCount, isDeterministicCalc }: {
  route: TurnRoute | null | undefined
  docCount: number
  graphCount: number
  mapCount: number
  checkCount: number
  isDeterministicCalc: boolean
}) {
  const questionTypeLabel = isDeterministicCalc ? 'Local calculation' : decisionLabel(route?.question_type)
  const items: Array<[string, string, string?]> = [
    ['Question type', questionTypeLabel, isDeterministicCalc ? 'deterministic_tool_result' : route?.question_type],
  ]
  if (route?.risk_level && !isDeterministicCalc) {
    items.push(['Sensitivity', sensitivityLabel(route.risk_level), route.risk_level])
  }
  if (docCount > 0) items.push(['Retrieved context', `${docCount} retrieved`])
  if (graphCount > 0) items.push(['Graph', `${graphCount} linked`])
  if (checkCount > 0) items.push(['Checks', `${checkCount} checked`])
  if (mapCount > 0) items.push(['Map', `${mapCount} matched`])
  return (
    <dl className="answer-sources-metrics" aria-label="Evidence summary">
      {items.map(([label, value, title]) => (
        <div key={label}><dt>{label}</dt><dd title={title}>{value}</dd></div>
      ))}
    </dl>
  )
}

function AnswerDisclosure({ heading, children, open = false }: {
  heading: [string, string]
  children: ReactNode
  open?: boolean
}) {
  return (
    <details className="workspace-disclosure answer-sources-disclosure" open={open}>
      <summary><span>{heading[0]}</span><small>{heading[1]}</small></summary>
      <div className="answer-sources-disclosure-body">{children}</div>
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

export function AnswerSourcesDialog({ turn }: { turn: Turn | null }) {
  const docs = turn?.trace?.retrieved_docs || []
  const retrievedDocCount = docs.length
  const liveToolCards = publicToolCards(turn)
  const mapEvidenceCards = mapContextEvidenceCards(turn)
  const sourceCheckSummary = buildSourceCheckSummary(liveToolCards, mapEvidenceCards)
  const traceToolGroups = buildTraceToolGroups(turn, mapEvidenceCards)
  const graphHits = turn?.trace?.graph_hits || []
  const route = turn?.trace?.route
  const activeEvidenceGroups = traceToolGroups.filter((group) => group.items.length > 0).length
  const totalCheckCount = traceToolGroups.reduce((sum, group) => sum + group.items.length, 0)
  const knowledgeCoverage = turn?.knowledge_coverage as AnswerTimeKnowledgeCoverage | undefined
  const [knowledgeCoverageLabel, knowledgeCoverageVerified] = knowledgeCoverageView(knowledgeCoverage)
  const knowledgeSourceIds = knowledgeCoverage?.boundaries.flatMap((boundary) => [
    ...(boundary.retrieved_source_ids || []),
    ...(boundary.retrieved_context_source_ids || []),
  ]) || []
  const knowledgeJurisdictions = knowledgeCoverage?.boundaries.map((boundary) => boundary.jurisdiction) || []
  const answerModelIdentity = turn?.system_state?.model_identity
  const answerModelLineage = answerModelLineageView(turn)
  const answerOrigin = answerExecutionOrigin(turn)
  const answerReceipt = turn?.answer_integrity_receipt
  const fieldLineage = turn?.trace?.metadata?.field_lineage as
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
  const compiledFieldContext = turn?.trace?.metadata?.field_context_compiler as Record<string, unknown> | undefined
  const hasCompiledContext = Boolean(
    compiledFieldContext && (
      compiledFieldContext.status === 'available'
      || Boolean(compiledFieldContext.imagery_observation)
      || (Array.isArray(compiledFieldContext.map_context) && compiledFieldContext.map_context.length > 0)
      || (Array.isArray(compiledFieldContext.live_context) && compiledFieldContext.live_context.length > 0)
      || (Array.isArray(compiledFieldContext.retained_context) && compiledFieldContext.retained_context.length > 0)
    ),
  )
  const isDeterministicCalc = Boolean(
    answerOrigin.finalOrigin === 'Local tool result'
    || answerOrigin.finalOrigin === 'Local tool clarification'
    || turn?.system_state?.generation_path?.startsWith('deterministic_tool'),
  )
  const evidenceCheckSummaryLabel = summarizeEvidenceChecks(
    traceToolGroups,
    sourceCheckSummary,
    isDeterministicCalc,
  )

  return (
    <div className="answer-sources-dialog">
      <section className="answer-sources-summary">
        <h2>Context &amp; evidence for this answer</h2>
        <p>{turn ? turn.user_message : 'Select an answer in Questions to inspect its sources.'}</p>
        {turn ? (
          <details className="answer-lineage-receipt" aria-label="Answer lineage">
            <summary>Technical receipt</summary>
            <div>
              <strong>Saved answer trace</strong>
              <span className={`lineage-state ${fieldLineage?.field_snapshot_sha256 ? 'verified' : 'legacy'}`}>
                {fieldLineage?.field_snapshot_sha256 ? 'Field context verified' : 'Session trace'}
              </span>
            </div>
            <dl>
              <div>
                <dt>Execution and final origin</dt>
                <dd>{answerOrigin.finalOrigin} · {answerOrigin.execution}{answerOrigin.detail ? `. ${answerOrigin.detail}` : ''}</dd>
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
                <dd>{answerModelIdentity?.configured_model_id || turn.system_state?.model_id || 'Not recorded'}</dd>
              </div>
              {fieldLineage?.field_history ? (
                <div>
                  <dt>Field record chain</dt>
                  <dd>
                    {fieldLineage.field_history.chain_valid ? 'Valid' : 'Needs review'}
                    {' · '}{fieldLineage.field_history.event_count || 0} records
                  </dd>
                </div>
              ) : null}
              {fieldLineage?.field_answer_history && (fieldLineage.field_answer_history.included_turn_count || 0) > 0 ? (
                <div>
                  <dt>Prior answer context</dt>
                  <dd>
                    {fieldLineage.field_answer_history.included_turn_count} reviewed/history turn
                    {fieldLineage.field_answer_history.included_turn_count === 1 ? '' : 's'} consulted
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
                  <dt>Answer integrity</dt>
                  <dd>
                    <span className={`lineage-state ${answerReceipt.status === 'verified' ? 'verified' : 'legacy'}`}>
                      {answerReceipt.status === 'verified' ? 'Content verified' : readableLabel(answerReceipt.status)}
                    </span>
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
          </details>
        ) : null}
        <AnswerMetrics
          route={route}
          docCount={retrievedDocCount}
          graphCount={graphHits.length}
          mapCount={mapEvidenceCards.length}
          checkCount={totalCheckCount}
          isDeterministicCalc={isDeterministicCalc}
        />
        {activeEvidenceGroups > 0 || liveToolCards.length > 0 || mapEvidenceCards.length > 0 ? (
          <AnswerDisclosure heading={['Evidence checks', evidenceCheckSummaryLabel]}>
            <TraceToolGroupPanel groups={traceToolGroups} />
            {liveToolCards.length > 0 || mapEvidenceCards.length > 0 ? (
              <SourceCheckSummaryPanel summary={sourceCheckSummary} />
            ) : null}
          </AnswerDisclosure>
        ) : null}
      </section>
      {mapEvidenceCards.length > 0 ? (
        <AnswerDisclosure heading={['Map context', summarizeStructuredEvidenceCards(mapEvidenceCards)]}>
          <StructuredEvidenceList cards={mapEvidenceCards} emptyLabel="None." />
        </AnswerDisclosure>
      ) : null}
      {hasCompiledContext ? (
        <AnswerDisclosure heading={['Compiled field context', compiledFieldContext?.status === 'available' ? 'source-bound values retained' : 'field details']}>
          <CompiledFieldContextPanel receipt={compiledFieldContext} />
        </AnswerDisclosure>
      ) : null}
      {liveToolCards.length > 0 ? (
        <AnswerDisclosure heading={['Live public sources', summarizePublicToolCards(liveToolCards)]}>
          <PublicToolSourceList tools={liveToolCards} emptyLabel="None." />
        </AnswerDisclosure>
      ) : null}
      {retrievedDocCount > 0 ? (
        <AnswerDisclosure heading={['Retrieved context', `${retrievedDocCount} retrieved`]}>
          {docs.map((doc) => (
            <article key={`${doc.doc_id}-${doc.rank}`} className="source-row">
              <span>{doc.rank}</span>
              <div>
                <strong>{doc.title}</strong>
                <p>{doc.snippet || 'No snippet available.'}</p>
                <small>
                  {doc.source || readableLabel(doc.source_type)}
                  {doc.distribution_scope === 'local_only_not_for_redistribution' ? ' · local private' : ''}
                </small>
              </div>
            </article>
          ))}
        </AnswerDisclosure>
      ) : null}
      {graphHits.length > 0 ? (
        <AnswerDisclosure heading={['Graph context', `${graphHits.length} linked`]}>
          {graphHits.map((hit) => (
            <article key={hit.node_id}>
              <strong>{hit.name}</strong>
              <p>{hit.evidence}</p>
            </article>
          ))}
        </AnswerDisclosure>
      ) : null}
    </div>
  )
}

export default AnswerSourcesDialog
