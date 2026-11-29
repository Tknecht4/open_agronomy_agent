export type RuntimeAccess = 'checking' | 'available' | 'unavailable'
export type RuntimeNetworkMode = 'online' | 'offline' | 'unknown'

export type FieldAnswerCapability = {
  canGenerateAnswer: boolean
  state: 'checking' | 'runtime_online' | 'runtime_offline' | 'notes_only'
  badge: string
  detail: string
}

export function fieldAnswerCapability(
  runtimeAccess: RuntimeAccess,
  networkMode: RuntimeNetworkMode,
): FieldAnswerCapability {
  if (runtimeAccess === 'unavailable') {
    return {
      canGenerateAnswer: false,
      state: 'notes_only',
      badge: 'Server disconnected',
      detail: 'The local server is unreachable. Your question draft and field notes stay on this device.',
    }
  }
  if (runtimeAccess === 'checking') {
    return {
      canGenerateAnswer: false,
      state: 'checking',
      badge: 'Checking connection',
      detail: 'Checking connection to the local agronomy server.',
    }
  }
  if (networkMode === 'offline') {
    return {
      canGenerateAnswer: true,
      state: 'runtime_offline',
      badge: 'Offline',
      detail: 'Local answers are available. Live public internet lookups are paused.',
    }
  }
  if (networkMode === 'online') {
    return {
      canGenerateAnswer: true,
      state: 'runtime_online',
      badge: 'Connected',
      detail: 'Local answers and on-request public source checks are available.',
    }
  }
  return {
    canGenerateAnswer: true,
    state: 'runtime_offline',
    badge: 'Local only',
    detail: 'The local service is reachable; online source mode is not declared.',
  }
}

export function isRuntimeTransportFailure(error: unknown): boolean {
  const message = String(error instanceof Error ? error.message : error)
  return /failed to fetch|network ?error|network request failed|load failed|fetch failed/i.test(message)
}
