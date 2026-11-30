import type { ParsedSseEvent, StreamProgressStep } from './agronomyAppTypes'

export const parseSseEvent = (chunk: string): ParsedSseEvent | null => {
  const lines = chunk.split('\n')
  let eventName = 'message'
  let dataText = ''
  for (const line of lines) {
    if (line.startsWith('event:')) {
      eventName = line.slice('event:'.length).trim()
    }
    if (line.startsWith('data:')) {
      const value = line.slice('data:'.length).trim()
      dataText = `${dataText}${dataText ? '\n' : ''}${value}`
    }
  }
  if (!dataText) return null
  try {
    return { event: eventName, payload: JSON.parse(dataText) as Record<string, unknown> }
  } catch {
    return null
  }
}

export const readSseStream = async (
  response: Response,
  onEvent: (event: ParsedSseEvent) => void,
): Promise<void> => {
  const reader = response.body?.getReader()
  if (!reader) {
    const text = await response.text()
    text.split('\n\n').map(parseSseEvent).forEach((event) => {
      if (event) onEvent(event)
    })
    return
  }
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const chunk = await reader.read()
    if (chunk.done) {
      buffer += decoder.decode()
      break
    }
    buffer += decoder.decode(chunk.value, { stream: true })
    const pieces = buffer.split('\n\n')
    buffer = pieces.pop() || ''
    for (const piece of pieces) {
      const event = parseSseEvent(piece)
      if (event) onEvent(event)
    }
  }
  if (buffer.trim()) {
    const event = parseSseEvent(buffer)
    if (event) onEvent(event)
  }
}

const positiveFiniteNumber = (...values: unknown[]): number | undefined => {
  for (const value of values) {
    if (typeof value === 'number' && Number.isFinite(value) && value > 0) return value
  }
  return undefined
}

export const streamProgressFromPayload = (
  payload: Record<string, unknown>,
  kind: StreamProgressStep['kind'],
): StreamProgressStep => ({
  label: String(payload.label || (kind === 'heartbeat' ? 'Working locally' : 'Working')),
  detail: String(payload.detail || ''),
  progress: Math.max(0, Math.min(100, Number(payload.progress || 0))),
  elapsedMs: Math.max(0, Number(payload.elapsed_ms || 0)),
  kind,
  stageId: typeof payload.stage_id === 'string' ? payload.stage_id : undefined,
  status: typeof payload.stage_status === 'string' ? payload.stage_status : undefined,
  category: typeof payload.category === 'string' ? payload.category : undefined,
  durationMs: typeof payload.duration_ms === 'number' ? payload.duration_ms : undefined,
  tokensGenerated: positiveFiniteNumber(payload.tokens_generated, payload.token_count, payload.tokens),
  tokensPerSecond: positiveFiniteNumber(payload.tokens_per_second, payload.tok_per_sec, payload.tps),
})

export const formatElapsed = (elapsedMs: number): string => {
  if (elapsedMs < 1000) return '<1s'
  return `${Math.round(elapsedMs / 1000)}s`
}
