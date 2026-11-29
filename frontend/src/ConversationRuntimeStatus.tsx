import { useState } from 'react'
import type { Turn } from './types'

type Receipt = Record<string, unknown>

const record = (value: unknown): Receipt => value && typeof value === 'object' && !Array.isArray(value)
  ? value as Receipt : {}
const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
const positiveCount = (value: unknown): number | null => {
  const result = count(value)
  return result !== null && result > 0 ? result : null
}
const rate = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null

export function ConversationRuntimeStatus({ turn }: { turn: Turn | null }) {
  const [expanded, setExpanded] = useState(false)
  const metadata = record(turn?.trace?.metadata)
  const budget = record(metadata.context_budget)
  const stats = record(metadata.generation_stats)
  const hasBudget = budget.schema_version === 'open_agronomy_agent.context_budget.v1'
  const budgetStatus = hasBudget && typeof budget.status === 'string' && budget.status.trim()
    ? budget.status.replace(/_/g, ' ') : null
  const input = hasBudget ? count(budget.input_tokens) : null
  const limit = hasBudget ? positiveCount(budget.context_limit_tokens) : null
  const reserve = hasBudget ? count(budget.reserved_output_tokens) : null
  const remaining = hasBudget ? count(budget.remaining_tokens) : null
  const included = hasBudget ? count(budget.history_turns_included) : null
  const omitted = hasBudget ? count(budget.history_turns_omitted) : null
  const available = hasBudget ? count(budget.history_turns_available) : null
  const basis = budget.token_count_basis === 'tokenizer' || budget.token_count_basis === 'provider'
    ? 'exact' : budget.token_count_basis === 'estimated_characters' ? 'estimated' : null
  const limitLabel = budget.limit_basis === 'configured' ? 'configured operating budget'
    : budget.limit_basis === 'model' ? 'reported model limit' : null
  const decode = rate(stats.generation_tps)
  const prompt = rate(stats.prompt_tps)
  const cache = stats.prompt_cache_status === 'reused_saved_prefix' ? 'reused saved prefix'
    : stats.prompt_cache_status === 'prepared_this_request' ? 'prepared this request'
      : stats.prompt_cache_status === 'miss' ? 'miss'
        : stats.prompt_cache_status === 'disabled' ? 'disabled'
          : null
  const cachedTokens = count(stats.cached_prompt_tokens)
  const uncachedTokens = count(stats.uncached_prompt_tokens)
  const formatRate = (value: number) => `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })} tokens/s`

  const detailRows: string[] = []
  if (input !== null) {
    const basisNote = basis ? ` (${basis}${basis === 'estimated' ? ' character estimate' : ''})` : ''
    detailRows.push(`Input: ${input.toLocaleString()} tokens${basisNote}`)
  }
  const limitParts: string[] = []
  if (limit !== null) limitParts.push(`Limit: ${limit.toLocaleString()} tokens${limitLabel ? ` (${limitLabel})` : ''}`)
  if (reserve !== null) limitParts.push(`output reserved: ${reserve.toLocaleString()}`)
  if (remaining !== null) limitParts.push(`remaining: ${remaining.toLocaleString()}`)
  if (limitParts.length) detailRows.push(limitParts.join('; '))
  if (budgetStatus) detailRows.push(`Budget status: ${budgetStatus}`)
  const historyParts: string[] = []
  if (included !== null) historyParts.push(`${included.toLocaleString()} included`)
  if (omitted !== null) historyParts.push(`${omitted.toLocaleString()} omitted`)
  if (available !== null) historyParts.push(`${available.toLocaleString()} available`)
  if (historyParts.length) detailRows.push(`History turns: ${historyParts.join(', ')}`)
  const speedParts: string[] = []
  if (decode !== null) speedParts.push(`Model decode: ${formatRate(decode)}`)
  if (prompt !== null) speedParts.push(`prompt processing: ${formatRate(prompt)}`)
  if (speedParts.length) detailRows.push(speedParts.join('; '))
  if (cache) {
    const cacheTokens: string[] = []
    if (cache === 'reused saved prefix' || cache === 'prepared this request' || cache === 'miss') {
      if (cachedTokens !== null) cacheTokens.push(`${cachedTokens.toLocaleString()} cached`)
      if (uncachedTokens !== null) cacheTokens.push(`${uncachedTokens.toLocaleString()} uncached`)
    }
    detailRows.push(`Prompt KV cache: ${cache}${cacheTokens.length ? `; ${cacheTokens.join(' and ')} prompt tokens` : ''}`)
  }

  const hasSummaryMetrics = input !== null || decode !== null

  return (
    <div className="conversation-runtime" aria-label="Last request runtime status">
      <div className="conversation-runtime-summary">
        <span>Last request</span>
        {input !== null ? (
          <span>
            Context {input.toLocaleString()}{limit === null ? '' : ` / ${limit.toLocaleString()}`}{basis ? ` · ${basis}` : ''}
          </span>
        ) : null}
        {decode !== null ? <span>Decode {formatRate(decode)}</span> : null}
        {!hasSummaryMetrics ? <span>No model metrics recorded</span> : null}
      </div>
      {detailRows.length ? (
        <div
          className={`conversation-runtime-details${expanded ? ' expanded' : ''}`}
          onKeyDown={(event) => {
            if (event.key === 'Escape' && expanded) {
              event.preventDefault()
              setExpanded(false)
            }
          }}
        >
          <button
            type="button"
            aria-expanded={expanded}
            aria-controls="last-request-details"
            onClick={() => setExpanded((current) => !current)}
          >
            {expanded ? 'Hide details' : 'Details'}
          </button>
          {expanded ? (
            <div id="last-request-details" className="conversation-runtime-inline">
              {detailRows.map((line) => (
                <p key={line}>{line}</p>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
