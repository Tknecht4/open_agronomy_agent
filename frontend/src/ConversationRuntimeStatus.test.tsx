import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ConversationRuntimeStatus } from './ConversationRuntimeStatus'
import type { Turn } from './types'

const turnWith = (context_budget: unknown, generation_stats: unknown): Turn => ({
  turn_id: 'retained', user_message: 'Question', answer: 'Answer', answer_status: 'draft',
  trace: { metadata: { context_budget, generation_stats } },
})

describe('last request runtime status', () => {
  it('labels recorded budget, speed, and cache metrics inline without floating over the thread', () => {
    render(<ConversationRuntimeStatus turn={turnWith({
      schema_version: 'open_agronomy_agent.context_budget.v1',
      status: 'estimated_within_budget',
      input_tokens: 640, token_count_basis: 'estimated_characters',
      context_limit_tokens: 4096, limit_basis: 'configured', reserved_output_tokens: 400,
      remaining_tokens: 3056, history_turns_available: 4, history_turns_included: 2,
      history_turns_omitted: 2,
    }, { generation_tps: 31.25, prompt_tps: 80, prompt_cache_enabled: true,
      prompt_cache_status: 'reused_saved_prefix',
      prompt_cache_hit: true, cached_prompt_tokens: 320, uncached_prompt_tokens: 320 })} />)
    expect(screen.getByLabelText('Last request runtime status')).toHaveTextContent('Context 640 / 4,096 · estimated')
    expect(screen.getByLabelText('Last request runtime status')).toHaveTextContent('Decode 31.3 tokens/s')
    fireEvent.click(screen.getByRole('button', { name: 'Details' }))
    expect(screen.getByText(/configured operating budget/)).toBeInTheDocument()
    expect(screen.getByText('Budget status: estimated within budget')).toBeInTheDocument()
    expect(screen.getByText(/2 included, 2 omitted, 4 available/)).toBeInTheDocument()
    expect(screen.getByText(/prompt processing: 80 tokens\/s/)).toBeInTheDocument()
    expect(screen.getByText(/Prompt KV cache: reused saved prefix; 320 cached and 320 uncached/)).toBeInTheDocument()
  })

  it('hides unavailable and invalid telemetry rows instead of rendering dead unavailable labels', () => {
    render(<ConversationRuntimeStatus turn={turnWith({
      schema_version: 'open_agronomy_agent.context_budget.v1',
      input_tokens: Number.NaN, context_limit_tokens: 8192, limit_basis: 'model',
      token_count_basis: 'unavailable', history_turns_included: 0,
    }, { generation_tps: 0, prompt_tps: Number.POSITIVE_INFINITY })} />)
    expect(screen.getByLabelText('Last request runtime status')).toHaveTextContent('No model metrics recorded')
    expect(screen.queryByText(/unavailable/i)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Details' }))
    expect(screen.getByText(/reported model limit/)).toBeInTheDocument()
    expect(screen.getByText('History turns: 0 included')).toBeInTheDocument()
    expect(screen.queryByText(/Model decode/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Prompt KV cache/)).not.toBeInTheDocument()
    expect(screen.queryByText(/unavailable/i)).not.toBeInTheDocument()
  })

  it('distinguishes a prefix prepared during this request from a saved-prefix reuse', () => {
    render(<ConversationRuntimeStatus turn={turnWith(null, {
      prompt_cache_enabled: true, prompt_cache_status: 'prepared_this_request',
      prompt_cache_hit: false, cached_prompt_tokens: 120, uncached_prompt_tokens: 30,
    })} />)
    fireEvent.click(screen.getByRole('button', { name: 'Details' }))
    expect(screen.getByText(/Prompt KV cache: prepared this request; 120 cached and 30 uncached/)).toBeInTheDocument()
    expect(screen.queryByText(/reused saved prefix/)).not.toBeInTheDocument()
  })

  it('does not infer saved-prefix reuse from a historical hit flag without an explicit cache status', () => {
    render(<ConversationRuntimeStatus turn={turnWith(null, {
      prompt_cache_enabled: true, prompt_cache_hit: true,
      cached_prompt_tokens: 120, uncached_prompt_tokens: 30,
    })} />)
    expect(screen.queryByRole('button', { name: 'Details' })).not.toBeInTheDocument()
    expect(screen.queryByText(/reused saved prefix/)).not.toBeInTheDocument()
  })

  it('toggles details on click and dismisses with Escape', () => {
    render(<ConversationRuntimeStatus turn={turnWith({
      schema_version: 'open_agronomy_agent.context_budget.v1',
      input_tokens: 120, context_limit_tokens: 4096,
    }, null)} />)
    const button = screen.getByRole('button', { name: 'Details' })
    expect(button).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(button)
    expect(screen.getByRole('button', { name: 'Hide details' })).toHaveAttribute('aria-expanded', 'true')

    fireEvent.keyDown(screen.getByRole('button', { name: 'Hide details' }), { key: 'Escape' })
    expect(screen.getByRole('button', { name: 'Details' })).toHaveAttribute('aria-expanded', 'false')
  })
})
