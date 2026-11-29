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
      <p>{origin.detail}</p>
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
        <p>
          These map and public-source values informed this turn as regional or gridded context. They are not field measurements.
        </p>
        <a href="#evidence" onClick={event => { event.preventDefault(); onReviewEvidence() }}>View sources and freshness</a>
      </div>
    </details>
  )
}

export function StreamProgressPanel({ steps, draft }: { steps: StreamProgressStep[]; draft: string }) {
  const latest = steps[steps.length - 1]
  const visibleSteps = steps.filter((step) => step.kind === 'step').slice(-5)
  if (!latest) return null
  return (
    <div className="stream-progress" aria-live="polite">
      <div className="stream-progress-header">
        <strong>{latest.label}</strong>
        <span>{formatElapsed(latest.elapsedMs)}</span>
      </div>
      <div className="stream-progress-bar" aria-label="Agent progress">
        <div style={{ width: `${latest.progress}%` }} />
      </div>
      <details className="progress-details">
        <summary>Execution details</summary>
        <p>{latest.detail}</p>
        <ol>
          {visibleSteps.map((step) => (
            <li key={`${step.stageId || step.label}-${step.elapsedMs}`} className={`stream-step status-${step.status || 'ok'}`}>
              <span>{step.label}</span>
              {step.category ? <small>{step.category}</small> : null}
            </li>
          ))}
        </ol>
      </details>
      {!draft ? <small>The answer appears after the agent finishes its checks.</small> : null}
    </div>
  )
}
