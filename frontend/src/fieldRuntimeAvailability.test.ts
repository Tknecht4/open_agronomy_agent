import { describe, expect, it } from 'vitest'
import { fieldAnswerCapability, isRuntimeTransportFailure } from './fieldRuntimeAvailability'

describe('farmer-facing runtime availability', () => {
  it('distinguishes offline mode, connected mode, and server disconnection with plain labels', () => {
    expect(fieldAnswerCapability('available', 'online')).toMatchObject({
      canGenerateAnswer: true,
      state: 'runtime_online',
      badge: 'Connected',
    })
    expect(fieldAnswerCapability('available', 'offline')).toMatchObject({
      canGenerateAnswer: true,
      state: 'runtime_offline',
      badge: 'Offline',
    })
    expect(fieldAnswerCapability('unavailable', 'offline')).toMatchObject({
      canGenerateAnswer: false,
      state: 'notes_only',
      badge: 'Server disconnected',
    })
  })

  it('does not imply live-source availability when runtime source mode is unknown', () => {
    expect(fieldAnswerCapability('available', 'unknown')).toMatchObject({
      canGenerateAnswer: true,
      badge: 'Local only',
    })
  })

  it('recognizes browser transport failures without treating every server error as disconnection', () => {
    expect(isRuntimeTransportFailure(new TypeError('Failed to fetch'))).toBe(true)
    expect(isRuntimeTransportFailure(new Error('Network request failed'))).toBe(true)
    expect(isRuntimeTransportFailure(new Error('500: model host unavailable'))).toBe(false)
  })
})
