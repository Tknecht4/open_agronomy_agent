import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { AnswerContextDisclosure, FormattedAnswer } from './OpenAgronomyApp'
import { StreamProgressPanel } from './AnswerRendering'
import { streamProgressFromPayload } from './sseStream'


describe('FormattedAnswer', () => {
  it('renders an official HTTPS reference as a safe external link', () => {
    render(
      <FormattedAnswer text="When connected, check [Nutrient Management](https://example.gov/agriculture/nutrients)." />,
    )

    const link = screen.getByRole('link', { name: 'Nutrient Management' })
    expect(link).toHaveAttribute('href', 'https://example.gov/agriculture/nutrients')
  })

  it('does not turn a non-HTTPS Markdown target into a clickable link', () => {
    const { container } = render(<FormattedAnswer text="Do not open [unsafe](javascript:alert(1))." />)

    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(container).toHaveTextContent('Do not open unsafe.')
  })

  it('preserves spaced numeric ranges instead of inventing list bullets', () => {
    const { container } = render(<FormattedAnswer text="Mapped slope is 0 - 2% across the dominant polygon." />)

    expect(screen.getByText('Mapped slope is 0 - 2% across the dominant polygon.')).toBeInTheDocument()
    expect(container.querySelector('li')).toBeNull()
  })

  it('renders compact model-produced star bullets as separate list rows', () => {
    const { container } = render(
      <FormattedAnswer text="Checks: * **Method:** Confirm Olsen. * **Units:** Confirm ppm." />,
    )

    expect(container.querySelectorAll('li')).toHaveLength(2)
    expect(screen.getByText('Confirm Olsen.')).toBeInTheDocument()
    expect(screen.getByText('Confirm ppm.')).toBeInTheDocument()
  })

  it('renders headings, numbered steps, blockquotes, and code without raw HTML', () => {
    const { container } = render(
      <FormattedAnswer text={'## Next steps\n\n1. Compare zones\n2. Sample roots\n\n> Regional prior only.\n\nUse `EC`.\n\n<script>alert(1)</script>'} />,
    )

    expect(screen.getByRole('heading', { name: 'Next steps' })).toBeInTheDocument()
    expect(container.querySelectorAll('ol li')).toHaveLength(2)
    expect(container.querySelector('blockquote')).toHaveTextContent('Regional prior only.')
    expect(container.querySelector('code')).toHaveTextContent('EC')
    expect(container.querySelector('script')).toBeNull()
    expect(screen.queryByText('alert(1)')).not.toBeInTheDocument()
  })

  it('keeps source context compact until a reader expands it', () => {
    const onReviewEvidence = vi.fn()
    render(
      <AnswerContextDisclosure
        receipt={{
          map_context: [{ label: 'AAFC Alberta Detailed Soil Survey' }],
          live_context: [{ label: 'NASA POWER daily weather' }],
        }}
        onReviewEvidence={onReviewEvidence}
      />,
    )

    expect(screen.getByText('Context used')).toBeInTheDocument()
    expect(screen.getByText('AAFC Alberta Detailed Soil Survey · NASA POWER daily weather')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'View sources and freshness' })).not.toBeVisible()

    fireEvent.click(screen.getByText('Context used'))
    expect(screen.getByRole('button', { name: 'View sources and freshness' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'View sources and freshness' }))
    expect(onReviewEvidence).toHaveBeenCalledOnce()
  })

  it('renders live StreamProgressPanel stage, elapsed time, and token rate without static boilerplate', () => {
    const steps = [
      streamProgressFromPayload({
        label: 'Preparing field context',
        detail: 'Preparing field geometry.',
        progress: 12,
        elapsed_ms: 400,
        stage_id: 'request.field_context',
        category: 'field context',
      }, 'step'),
      streamProgressFromPayload({
        label: 'Generating answer locally',
        detail: 'Generated 32 tokens · 16.0 tok/s',
        progress: 70,
        elapsed_ms: 2100,
        stage_id: 'model.decode_stream',
        category: 'model',
        tokens_generated: 32,
        tokens_per_second: 16.0,
      }, 'step'),
      streamProgressFromPayload({
        label: 'Generating answer locally',
        detail: 'Generated 64 tokens · 18.5 tok/s',
        progress: 82,
        elapsed_ms: 3500,
        stage_id: 'model.decode_stream',
        category: 'model',
        tokens_generated: 64,
        tokens_per_second: 18.5,
      }, 'step'),
      streamProgressFromPayload({
        label: 'Working locally',
        detail: 'The backend is still running the current stage; no field data has left this local server.',
        progress: 84,
        elapsed_ms: 4300,
        stage_id: 'backend.heartbeat',
      }, 'heartbeat'),
    ]

    const { container } = render(<StreamProgressPanel steps={steps} draft="" />)
    expect(screen.getByText('Generating answer locally', { selector: 'strong' })).toBeInTheDocument()
    expect(screen.getByText('64 tok · 18.5 tok/s · 4s')).toBeInTheDocument()
    expect(screen.getByText('Generated 64 tokens · 18.5 tok/s')).toBeInTheDocument()
    expect(screen.queryByText(/The answer appears after the agent finishes/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/no field data has left this local server/i)).not.toBeInTheDocument()
    expect(screen.getByText('Stages (2)')).toBeInTheDocument()
    expect(container.querySelectorAll('.progress-details li')).toHaveLength(2)
  })
})
