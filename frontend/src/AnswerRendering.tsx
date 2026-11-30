import ReactMarkdown from 'react-markdown'
import { answerExecutionOrigin } from './answerExecutionOrigin'
import type { StreamProgressStep } from './agronomyAppTypes'
import { formatElapsed } from './sseStream'
import type { Turn } from './types'

const normalizeChatMarkdown = (text: string): string =>
  text
    .replace(/\s+\*\s+(?=\*\*)/g, '\n* ')
    .replace(/\n{3,}/g, '\n\n')
    .trim()

const safeMarkdownUrl = (url: string): string => (/^https:\/\//i.test(url) ? url : '')

export const answerModelLineageView = (
  turn: Turn | null | undefined,
): { label: string; status: string } => {
  const identity = turn?.system_state?.model_identity
  const origin = answerExecutionOrigin(turn)
  if (!identity) {
    return { label: 'Response model identity', status: 'Not recorded' }
  }
  if (origin.modelResponseBound) {
    return { label: 'Answer generation model', status: 'Response identity bound' }
  }
  return {
    label: 'Response model identity',
    status: identity.response_model_id
      ? `Recorded identity · ${origin.finalOrigin.toLowerCase()}`
      : 'Not recorded · configured model does not establish answer generation',
  }
}

export function FormattedAnswer({ text }: { text: string }) {
  return (
    <div className="formatted-answer">
      <ReactMarkdown
        skipHtml
        urlTransform={safeMarkdownUrl}
        components={{
          a: ({ href, children }) => href?.startsWith('https://')
            ? <a href={href} target="_blank" rel="noreferrer">{children}</a>
            : <span>{children}</span>,
        }}
      >
        {normalizeChatMarkdown(text)}
      </ReactMarkdown>
    </div>
  )
}

export function AnswerOriginLabel({ turn }: { turn: Turn }) {
  const origin = answerExecutionOrigin(turn)
  return (
    <details className="answer-origin-details">
      <summary>
        {origin.status === 'conflicting'
          ? 'How this answer was made · conflicting records'
          : origin.status === 'unavailable'
            ? 'How this answer was made · incomplete records'
            : 'How this answer was made'}
      </summary>
      <p aria-label="Answer execution and origin">{origin.finalOrigin} · {origin.execution}</p>
      {origin.detail ? <p>{origin.detail}</p> : null}
    </details>
  )
}

export function AnswerContextDisclosure({
  receipt,
  onReviewEvidence,
}: {
  receipt: Record<string, unknown> | undefined
  onReviewEvidence: () => void
}) {
  const mapContext = Array.isArray(receipt?.map_context) ? receipt.map_context : []
  const liveContext = Array.isArray(receipt?.live_context) ? receipt.live_context : []
  const retainedContext = Array.isArray(receipt?.retained_context) ? receipt.retained_context : []
  const labels = [...mapContext, ...liveContext, ...retainedContext]
    .map((value) => {
      const item = value && typeof value === 'object' ? value as Record<string, unknown> : {}
      return typeof item.label === 'string' ? item.label.trim() : ''
    })
    .filter((label, index, values) => Boolean(label) && values.indexOf(label) === index)
    .slice(0, 3)

  if (!labels.length) {
    return null
  }

  return (
    <details className="answer-context-disclosure">
      <summary>
        <span>Context used</span>
        <small>{labels.join(' · ')}</small>
      </summary>
      <div>
        <button type="button" className="text-button" onClick={onReviewEvidence}>View sources and freshness</button>
      </div>
    </details>
  )
}

const GENERIC_HEARTBEAT_DETAIL =
  'The backend is still running the current stage; no field data has left this local server.'

const deduplicateProgressSteps = (steps: StreamProgressStep[]): StreamProgressStep[] => {
  const ordered: StreamProgressStep[] = []
  const indexByKey = new Map<string, number>()
  for (const step of steps) {
    if (step.kind !== 'step') continue
    const key = step.stageId || step.label
    const existingIndex = indexByKey.get(key)
    if (existingIndex === undefined) {
      indexByKey.set(key, ordered.length)
      ordered.push(step)
    } else {
      ordered[existingIndex] = step
    }
  }
  return ordered.slice(-6)
}

const formatGenerationRate = (step: StreamProgressStep | undefined): string => {
  if (!step) return ''
  const parts: string[] = []
  if (typeof step.tokensGenerated === 'number' && Number.isFinite(step.tokensGenerated) && step.tokensGenerated > 0) {
    parts.push(`${Math.round(step.tokensGenerated)} tok`)
  }
  if (typeof step.tokensPerSecond === 'number' && Number.isFinite(step.tokensPerSecond) && step.tokensPerSecond > 0) {
    parts.push(`${step.tokensPerSecond.toFixed(1)} tok/s`)
  }
  return parts.join(' · ')
}

export function StreamProgressPanel({ steps, draft }: { steps: StreamProgressStep[]; draft: string }) {
  const latest = steps[steps.length - 1]
  if (!latest) return null
  const visibleSteps = deduplicateProgressSteps(steps)
  const latestStep = visibleSteps[visibleSteps.length - 1]
  const activeLabel = latest.kind === 'heartbeat' && latest.label === 'Working locally' && latestStep
    ? latestStep.label
    : latest.label
  const rawDetail = latest.detail.trim()
  const activeDetail = latest.kind === 'heartbeat' && (!rawDetail || rawDetail === GENERIC_HEARTBEAT_DETAIL)
    ? (latestStep?.detail.trim() || '')
    : rawDetail
  const rateLabel = formatGenerationRate(latest) || formatGenerationRate(latestStep)
  const elapsedLabel = formatElapsed(latest.elapsedMs)
  const metaParts = [rateLabel, elapsedLabel].filter(Boolean)
  return (
    <div className="stream-progress" aria-live="polite">
      <div className="stream-progress-header">
        <strong>{activeLabel}</strong>
        <span className="stream-progress-meta">{metaParts.join(' · ')}</span>
      </div>
      <div className="stream-progress-bar" aria-label="Agent progress">
        <div style={{ width: `${latest.progress}%` }} />
      </div>
      {activeDetail && !draft ? <p className="stream-progress-detail">{activeDetail}</p> : null}
      {visibleSteps.length > 1 ? (
        <details className="progress-details">
          <summary>Stages ({visibleSteps.length})</summary>
          <ol>
            {visibleSteps.map((step) => (
              <li key={step.stageId || `${step.label}-${step.elapsedMs}`} className={`stream-step status-${step.status || 'ok'}`}>
                <span>{step.label}</span>
                {step.category ? <small>{step.category}</small> : null}
              </li>
            ))}
          </ol>
        </details>
      ) : null}
    </div>
  )
}
