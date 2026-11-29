import { isBuiltInMapLayer } from './mapPresentation'
import {
  fieldGeometryGeoJson,
  type FieldGeometry,
  type FieldPoint,
} from './fieldGeometry'
import type { BoundaryImportSnapshot } from './boundaryImport'
import type { WorkspacePage as Page } from './WorkspaceNavigation'
import type { ModelProfile } from './ModelSettings'
import type { PrivateKnowledgeDoc, PrivateKnowledgeInspection } from './PrivateKnowledgePanel'
import type { RetrievedDoc, SessionRecord, ToolInvocation, Turn } from './types'

export type DemoMode = 'mock' | 'agronomic_rag' | 'baseline'

type NasaPowerMetric = {
  days?: number
  mean?: number
  sum?: number
}

export type NasaPowerResponse = {
  tool: 'nasa_power_daily'
  status?: string
  requested_day_count?: number
  observed_day_count?: number
  observation_start?: string | null
  observation_end?: string | null
  source: string
  cache_hit?: boolean
  latitude: number
  longitude: number
  start: string
  end: string
  parameter_summary?: Record<string, NasaPowerMetric>
  boundary?: string
}

export type NasaPowerState = {
  status: 'idle' | 'loading' | 'available' | 'partial_available' | 'unavailable' | 'error'
  payload?: NasaPowerResponse
  message?: string
}

export type GeoPriorCandidate = {
  label: string
  name: string
  layer: string
  system: string
  code: string
  confidence: number
  match_reason: string
  priors: string[]
  evidence_terms: string[]
  source: string
}

export type RegionalIntersection = {
  layer_id: string
  layer_label: string
  system: string
  code: string
  name: string
  label: string
  source_url?: string
  confidence: number
  coverage_estimate: number
  match_reason: string
  source: string
  boundary?: string
  source_scale?: number
  source_scale_label?: string
  source_scale_range?: string
  source_scale_note?: string
  map_unit?: string
  dominant_components?: Array<Record<string, unknown>>
  mapping_basis?: string
  drainage_class?: string
  capability_class?: string
  erosion_risk?: string
  soil_landscape_id?: string
  slope_class?: string
  surface_texture_group?: string
  soil_summary?: string
}

type GeoFeature = {
  type: 'Feature'
  id?: string
  geometry: { type: string; coordinates: unknown }
  properties?: Record<string, unknown>
}

type GeoFeatureCollection = {
  type: 'FeatureCollection'
  features: GeoFeature[]
}

export type OfficialLayerStatus = {
  layer_id: string
  label: string
  system: string
  source_url?: string
  status: 'matched' | 'error' | 'no_match' | string
  match_count: number | null
  message: string
}

export type GeoPriors = {
  location_text: string
  candidate_regions: GeoPriorCandidate[]
  regional_intersections?: RegionalIntersection[]
  regional_feature_collection?: GeoFeatureCollection
  geo_errors?: Array<{ layer_id: string; message: string }>
  official_layer_status?: OfficialLayerStatus[]
  boosted_namespaces: string[]
  evidence: string[]
  missing_context: string[]
  uncertainty: string
  used_as_prior_only: boolean
  not_field_specific_fact: boolean
  disclaimer: string
  ui_notice: string
  recommended_followups: string[]
}

export type ConfigResponse = {
  modes: string[]
  rag_configs: string[]
  models: string[]
  model_profiles?: ModelProfile[]
  prompt_versions: string[]
  default_rag_config: string
  network?: {
    mode: 'online' | 'offline' | string
    external_calls_allowed: boolean
    telemetry_enabled: boolean
  }
  knowledge_update?: {
    configured: boolean
    status: 'active' | 'no_active_update' | 'not_configured' | string
    package_id?: string | null
    previous_package_id?: string | null
    activated_at?: string | null
    operation?: string | null
    release_sequence?: number | null
    highest_release_sequence?: number | null
    expires_at?: string | null
    freshness_checked_at?: string | null
    signature_required: boolean
    signature_mode?: 'threshold_policy' | 'legacy_single_key' | 'unsigned_development' | 'not_configured' | string
    trust_policy_id?: string | null
    trust_policy_sequence?: number | null
    trust_policy_threshold?: number | null
    trust_policy_sha256?: string | null
    startup_validation: 'passed' | 'not_applicable' | string
  }
}

export type ParsedSseEvent = {
  event: string
  payload: Record<string, unknown>
}

export type StreamProgressStep = {
  label: string
  detail: string
  progress: number
  elapsedMs: number
  kind: 'step' | 'heartbeat'
  stageId?: string
  status?: string
  category?: string
  durationMs?: number
}

export type PublicAdapterSmokeCheck = {
  id?: string
  label?: string
  status?: 'passed' | 'missing' | 'failed' | string
  status_label?: string
  passed?: boolean
  mode?: string
  artifact_path?: string
  case_count?: number
  failure_count?: number
  case_ids?: string[]
  updated_at?: string
  boundary?: string
}

export type PublicAdapterReadinessItem = {
  id: string
  label: string
  provider: string
  status: 'ready' | 'needs_key' | 'monitor' | string
  status_label?: string
  credential_required: boolean
  configured: boolean
  required_env_vars?: string[]
  configured_env_vars?: string[]
  source?: string
  cache_dir?: string
  cache_entries?: number
  smoke_checks?: PublicAdapterSmokeCheck[]
  smoke_status?: 'passed' | 'missing' | 'failed' | 'not_required' | string
  field_context_required?: boolean
  trigger?: string
  demo_impact?: string
  boundary?: string
}

export type PublicAdapterReadiness = {
  schema_version: string
  generated_at?: string
  summary: {
    adapter_count: number
    ready_count: number
    needs_key_count: number
    monitor_count?: number
    key_gated_count?: number
    field_context_required_count?: number
    smoke_check_count?: number
    smoke_passed_count?: number
    smoke_missing_count?: number
    smoke_failed_count?: number
  }
  smoke_checks?: PublicAdapterSmokeCheck[]
  adapters: PublicAdapterReadinessItem[]
  boundary?: string
}

export type FieldProfile = {
  crop: string
  region: string
  jurisdiction: string
  acres: string
  concern: string
  notes: string
}

export type StoredField = FieldProfile & {
  id: string
  field_context_id?: string
  name: string
  geometry: FieldGeometry
  boundary_area_m2?: number | null
  regionalContext: string
  createdAt: string
  updatedAt?: string
  storageMode?: 'account_workspace' | 'device' | string
  geoPriors?: GeoPriors | null
  sourceBoundary?: string | null
  boundaryImport?: BoundaryImportSnapshot | null
  fieldRevision?: {
    snapshot_sha256?: string
    previous_snapshot_sha256?: string | null
    update_kind?: string
  } | null
}

export type DemoFieldsResponse = {
  schema_version: string
  storage: {
    mode: 'account_workspace' | string
    workspace_id?: string
    workspace_name?: string
    user_id?: string
    user_email?: string
    boundary?: string
  }
  fields: StoredField[]
}

export type DemoFieldSavedResponse = {
  schema_version: string
  storage: DemoFieldsResponse['storage']
  field: StoredField
}

type KnowledgeCoverageBoundary = {
  jurisdiction: string
  status: string
  requires_prompt_boundary?: boolean | null
  registered_source_ids?: string[]
  distributable_source_ids?: string[]
  retrieved_source_ids?: string[]
  retrieved_context_source_ids?: string[]
}

export type AnswerTimeKnowledgeCoverage = {
  schema_version?: string
  capture_status: 'captured' | 'captured_no_boundary' | 'not_captured' | 'invalid_snapshot' | string
  record_source?: 'trace_metadata' | 'legacy_agno_runtime_metadata' | string | null
  boundaries: KnowledgeCoverageBoundary[]
}

export type SampleProfile = FieldProfile & {
  id: string
  name: string
  mlra: string
  geometry: string
  initialGeometry?: FieldGeometry
}

const APP_PAGES: Page[] = ['farms', 'records', 'analyze', 'sources', 'privacy', 'about']
export const emptyGeometry: FieldGeometry = { kind: 'none' }
export const emptyFieldProfile: FieldProfile = {
  crop: '',
  region: '',
  jurisdiction: '',
  acres: '',
  concern: '',
  notes: '',
}

const sampleBoundary = (acres: number, south: number, west: number, north: number, east: number): FieldGeometry => ({
  kind: 'polygon',
  points: [
    { lat: south, lon: west },
    { lat: south, lon: east },
    { lat: north, lon: east },
    { lat: north, lon: west },
  ],
  acres,
})

export const sampleProfiles: SampleProfile[] = [
  {
    id: 'central-alberta-barley',
    name: 'Alberta barley field',
    crop: 'barley',
    region: 'Leduc County',
    jurisdiction: 'Alberta',
    acres: '160',
    concern: 'Low soil-test phosphorus and uneven early growth',
    notes: 'Compare normal and weak zones. Confirm soil-test method and units, pH, moisture, rooting, previous crops and inputs, yield goal, and current Alberta guidance before choosing a rate.',
    mlra: 'Alberta detailed soil survey context',
    geometry: 'Local Alberta soil intersection when the Prairie soil package is installed.',
    initialGeometry: sampleBoundary(160, 53.296, -113.608, 53.304, -113.592),
  },
  {
    id: 'regina-thematic-soil',
    name: 'Saskatchewan wheat field',
    crop: 'spring wheat',
    region: 'Regina Plain',
    jurisdiction: 'Saskatchewan',
    acres: '96',
    concern: 'how the mapped soil constraints should change scouting and crop planning',
    notes: 'Use mapped drainage, capability, erosion, slope, and surface texture as regional screening context. Confirm field variability, soil profile, nutrient status, salinity, compaction, drainage performance, and current Saskatchewan guidance before choosing a crop or rate.',
    mlra: 'Saskatchewan detailed soil survey context',
    geometry: 'Local Saskatchewan detailed-soil intersection when the Prairie spatial pack is installed.',
    initialGeometry: sampleBoundary(96, 50.447, -104.734, 50.453, -104.726),
  },
  {
    id: 'canola-acidity',
    name: 'Manitoba canola field',
    crop: 'canola',
    region: 'Aspen Parkland',
    jurisdiction: 'Manitoba',
    acres: '320',
    concern: 'Pale, patchy stand after a cool wet start',
    notes: 'Compare affected and normal strips, field position, rooting, moisture, fertility history, and soil or tissue evidence before calling sulfur deficiency.',
    mlra: 'Canadian prairie parkland context',
    geometry: 'Local Manitoba soil intersection when the Prairie soil package is installed.',
    initialGeometry: sampleBoundary(320, 49.865, -99.959, 49.875, -99.941),
  },
]

export const fallbackAdapterReadiness: PublicAdapterReadiness = {
  schema_version: 'open_agronomy_agent.public_adapter_readiness.v1',
  summary: {
    adapter_count: 0,
    ready_count: 0,
    needs_key_count: 0,
    key_gated_count: 0,
    field_context_required_count: 0,
    smoke_check_count: 0,
    smoke_passed_count: 0,
    smoke_missing_count: 0,
    smoke_failed_count: 0,
  },
  smoke_checks: [],
  adapters: [],
  boundary: 'Adapter readiness loads from the local API when available.',
}

export const pageHash = (page: Page): string => `#${page}`

export const pageFromHash = (hash: string): Page => {
  const [path, params] = hash.replace(/^#\/?/, '').split('?')
  const candidate = path.split(/[/&]/)[0]
  // Legacy #evidence links route into Questions (per-turn Sources & checks stays inline).
  if (candidate === 'evidence') return 'analyze'
  // Legacy #fields and #field-editor links route cleanly into Farms.
  if (candidate === 'fields' || candidate === 'field-editor' || (candidate === 'records' && new URLSearchParams(params).get('field'))) {
    return 'farms'
  }
  return APP_PAGES.includes(candidate as Page) ? (candidate as Page) : 'farms'
}

export const currentHashPage = (): Page => (typeof window === 'undefined' ? 'farms' : pageFromHash(window.location.hash))

export const privateKnowledgeForQuestion = (
  inspections: PrivateKnowledgeInspection[],
  question: string,
): PrivateKnowledgeDoc[] => {
  const queryTokens = new Set(
    question
      .toLocaleLowerCase()
      .split(/[^\p{L}\p{N}]+/u)
      .filter((token) => token.length >= 3),
  )
  return inspections
    .flatMap((inspection) => inspection.chunks)
    .map((doc) => {
      const tokens = new Set(
        `${doc.title} ${doc.text}`
          .toLocaleLowerCase()
          .split(/[^\p{L}\p{N}]+/u)
          .filter((token) => token.length >= 3),
      )
      const overlap = [...queryTokens].filter((token) => tokens.has(token)).length
      return {
        ...doc,
        score: queryTokens.size ? overlap / queryTokens.size : 0,
      }
    })
    .sort((left, right) => right.score - left.score || left.chunk_index - right.chunk_index)
    .slice(0, 6)
}

export const sampleConversationKey = (scenarioId: string) => `sample:${scenarioId}`
export const storedFieldConversationKey = (fieldId: string) => `field:${fieldId}`
export const freshConversationKey = (base: string) => {
  const suffix = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
  return `${base}:chat:${suffix}`
}

export const sessionContextValue = (session: SessionRecord, key: string): string => {
  const direct = session.context?.[key]
  if (typeof direct === 'string') return direct
  const extra = session.context?.extra
  if (extra && typeof extra === 'object' && typeof (extra as Record<string, unknown>)[key] === 'string') {
    return (extra as Record<string, string>)[key]
  }
  return ''
}

export const cleanSessionTitle = (raw: string | undefined, fallback: string): string => {
  const trimmed = (raw || '').trim()
  if (!trimmed) return fallback
  const cleaned = trimmed
    .replace(/\b(?:AAFC\s+)?(?:Alberta|Saskatchewan|Manitoba|British Columbia|Ontario|Quebec)?\s*Detailed Soil Survey\s+(?:[A-Z]{2,4}_)?SOIL_[A-Z0-9_-]+/gi, '')
    .replace(/\b(?:AB|SK|MB|BC|ON|QC|CA|US)_(?:SOIL|DSS|SLC|MLRA)_[A-Z0-9_-]+\b/g, '')
    .replace(/\bSOIL_[A-Z0-9]{6,}\b/g, '')
    .replace(/\s*[·\-|:]+\s*$/g, '')
    .replace(/^\s*[·\-|:]+\s*/g, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
  return cleaned || fallback
}

export const conversationLabels = (sessions: SessionRecord[], fallback: string): Map<string, string> => {
  const labels = sessions.map(session => {
    const title = cleanSessionTitle(session.title, fallback)
    const timestamp = session.updated_at || session.created_at
    const date = timestamp ? new Date(timestamp) : null
    const when = date && Number.isFinite(date.getTime())
      ? date.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
      : ''
    return when ? `${title} · ${when}` : title
  })
  const totals = new Map<string, number>()
  const used = new Set(labels)
  for (const label of labels) totals.set(label, (totals.get(label) || 0) + 1)
  return new Map(sessions.map((session, index) => {
    const label = labels[index]
    if (totals.get(label)! === 1) return [session.session_id, label]
    let ordinal = 1
    while (used.has(`${label} · Chat ${ordinal}`)) ordinal += 1
    const uniqueLabel = `${label} · Chat ${ordinal}`
    used.add(uniqueLabel)
    return [session.session_id, uniqueLabel]
  }))
}

export const sessionForField = (
  candidates: SessionRecord[],
  fieldConversationKey: string,
  fieldContextId = '',
): SessionRecord | undefined =>
  candidates.find((session) => {
    if (session.archived || session.status === 'archived') return false
    const sessionFieldId = sessionContextValue(session, 'field_context_id')
    const sessionKey = sessionContextValue(session, 'field_conversation_key')
    return fieldConversationKey
      ? sessionKey === fieldConversationKey
      : Boolean(fieldContextId && sessionFieldId === fieldContextId)
  })

export const readableLabel = (value: string | undefined): string => value?.replace(/_/g, ' ') || 'n/a'

export const defaultQuestion = (field: SampleProfile): string => {
  if (field.id === 'central-alberta-barley') {
    return 'This Alberta barley field has low soil-test phosphorus and uneven early growth. What should I compare and verify before choosing a phosphorus rate or placement strategy?'
  }
  if (field.id === 'regina-thematic-soil') {
    return 'This Saskatchewan spring wheat field has patchy emergence and white crusting in low areas. What should I compare and sample before deciding whether salinity is the cause or changing next year\'s crop plan?'
  }
  if (field.id === 'canola-acidity') {
    return 'This Manitoba canola field has a pale, patchy stand after a cool wet start. What should I compare and sample before deciding whether sulphur deficiency is the cause or choosing a corrective treatment?'
  }
  return `Use this ${field.jurisdiction} ${field.crop} field and map context to give me a practical agronomic read on ${field.concern.toLowerCase()}: what matters most, what should I do next, and what evidence would change the decision?`
}

export const geometryForScenario = (scenario: SampleProfile): FieldGeometry => {
  const geometry = scenario.initialGeometry
  if (!geometry || geometry.kind === 'none') return emptyGeometry
  if (geometry.kind === 'point') return { kind: 'point', point: { ...geometry.point } }
  if (geometry.kind === 'geojson') return structuredClone(geometry)
  return { kind: 'polygon', points: geometry.points.map((point) => ({ ...point })), acres: geometry.acres }
}

const storedFieldsKey = 'open-agronomy-agent.fields.v1'
const activeStoredFieldKey = 'open-agronomy-agent.active-field.v1'

export const loadStoredFields = (): StoredField[] => {
  try {
    const raw = window.localStorage.getItem(storedFieldsKey)
    return raw ? (JSON.parse(raw) as StoredField[]) : []
  } catch {
    return []
  }
}

export const saveStoredFields = (fields: StoredField[]): void => {
  try {
    window.localStorage.setItem(storedFieldsKey, JSON.stringify(fields))
  } catch {
    // Device fallback cache is optional; SQLite workspace remains authoritative.
  }
}

export const loadActiveStoredFieldId = (): string => {
  try {
    return window.localStorage.getItem(activeStoredFieldKey) || ''
  } catch {
    return ''
  }
}

export const persistActiveStoredFieldId = (fieldId: string): void => {
  try {
    if (fieldId) window.localStorage.setItem(activeStoredFieldKey, fieldId)
    else window.localStorage.removeItem(activeStoredFieldKey)
  } catch {
    // Field selection persistence is optional; workspace remains authoritative.
  }
}

export const fieldWeatherPoint = (geometry: FieldGeometry): FieldPoint | null => {
  if (geometry.kind === 'point') return geometry.point
  if (geometry.kind !== 'polygon' || geometry.points.length === 0) return null
  return geometry.points.reduce(
    (center, point) => ({
      lat: center.lat + point.lat / geometry.points.length,
      lon: center.lon + point.lon / geometry.points.length,
    }),
    { lat: 0, lon: 0 },
  )
}

export const powerMetricValue = (metric: NasaPowerMetric | undefined, key: 'mean' | 'sum', digits = 1): string => {
  const value = metric?.[key]
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—'
}

export const powerWindowDates = (): { start: string; end: string } => {
  const end = new Date()
  const start = new Date(end)
  start.setUTCDate(start.getUTCDate() - 2)
  const format = (date: Date) => date.toISOString().slice(0, 10).replace(/-/g, '')
  return { start: format(start), end: format(end) }
}

export const deviceRegionalPriors = (priors: GeoPriors): GeoPriors => {
  const candidateRegions = (priors.candidate_regions || []).filter(item => isBuiltInMapLayer(item.layer))
  const intersections = priors.regional_intersections?.filter(item => isBuiltInMapLayer(item.layer_id))
  const features = priors.regional_feature_collection
  const hasMappedContext = candidateRegions.length > 0 || Boolean(intersections?.length)
  return {
    ...priors,
    candidate_regions: candidateRegions,
    regional_intersections: intersections,
    regional_feature_collection: features && {
      ...features,
      features: (features.features || []).filter(item => isBuiltInMapLayer(item.properties?.layer_id)),
    },
    official_layer_status: priors.official_layer_status?.filter(item => isBuiltInMapLayer(item.layer_id)),
    geo_errors: priors.geo_errors?.filter(item => isBuiltInMapLayer(item.layer_id)),
    uncertainty: hasMappedContext ? priors.uncertainty : 'unknown',
  }
}

export const topDocs = (turn: Turn | null): RetrievedDoc[] => (turn?.trace?.retrieved_docs || []).slice(0, 4)

export const decisionLabel = (questionType: string | undefined): string => {
  if (!questionType) return 'Pending'
  if (questionType === 'fertility_diagnostic') return 'Crop stress'
  if (questionType === 'exam_review') return 'Explanation or calculation'
  const label = questionType.replace(/[_-]+/g, ' ')
  return `${label.charAt(0).toUpperCase()}${label.slice(1)}`
}

export const sensitivityLabel = (riskLevel: string | undefined): string => {
  if (!riskLevel) return 'Pending'
  if (riskLevel === 'low') return 'Low'
  if (riskLevel === 'medium') return 'Moderate'
  if (riskLevel === 'high') return 'High'
  return riskLevel
}

export const publicToolCards = (turn: Turn | null): ToolInvocation[] =>
  (turn?.trace?.tool_invocations || []).filter((tool) => tool.payload?.kind === 'public_adapter')

export const geometrySummary = (geometry: FieldGeometry): string => {
  if (geometry.kind === 'point') {
    return `point ${geometry.point.lat.toFixed(5)}, ${geometry.point.lon.toFixed(5)} · prior-only match`
  }
  if (geometry.kind === 'polygon') {
    return `${geometry.points.length} vertices · approx ${Math.round(geometry.acres).toLocaleString()} ac · editable boundary`
  }
  if (geometry.kind === 'geojson') return `${geometry.geojson.type} · complete imported boundary · ${Math.round(geometry.acres)} ac estimate`
  return 'No location or boundary recorded'
}

export const sameImageryCoordinates = (saved: FieldGeometry | undefined, current: FieldGeometry): boolean => {
  if (saved?.kind === 'geojson' && current.kind === 'geojson') return JSON.stringify(saved.geojson) === JSON.stringify(current.geojson)
  if (saved?.kind === 'point' && current.kind === 'point') {
    return Number.isFinite(saved.point?.lat) && Number.isFinite(saved.point?.lon)
      && saved.point.lat === current.point.lat && saved.point.lon === current.point.lon
  }
  if (saved?.kind !== 'polygon' || current.kind !== 'polygon'
    || !Array.isArray(saved.points) || !Array.isArray(current.points)) return false
  const coordinates = (geometry: Extract<FieldGeometry, { kind: 'polygon' }>) => {
    const points = geometry.points.map((point) => [point.lon, point.lat] as const)
    if (points.length > 3 && points[0][0] === points[points.length - 1][0]
      && points[0][1] === points[points.length - 1][1]) points.pop()
    return points
  }
  const savedPoints = coordinates(saved)
  const currentPoints = coordinates(current)
  return savedPoints.length >= 3 && savedPoints.length === currentPoints.length
    && savedPoints.every(([lon, lat], index) => Number.isFinite(lon) && Number.isFinite(lat)
      && lon === currentPoints[index][0] && lat === currentPoints[index][1])
}

export const fieldGeometryToGeoJson = fieldGeometryGeoJson

export const representativePointForGeometry = (geometry: FieldGeometry): FieldPoint | null => {
  if (geometry.kind === 'point') return geometry.point
  if (geometry.kind === 'polygon' && geometry.points.length > 0) {
    const lat = geometry.points.reduce((sum, point) => sum + point.lat, 0) / geometry.points.length
    const lon = geometry.points.reduce((sum, point) => sum + point.lon, 0) / geometry.points.length
    return { lat, lon }
  }
  return null
}

export const fieldContextIntersections = (items: RegionalIntersection[]) =>
  items.slice(0, 6).map((item) => ({
    layer_id: item.layer_id,
    system: item.system,
    code: item.code,
    name: item.name,
    source_url: item.source_url,
    confidence: item.confidence,
    coverage_estimate: item.coverage_estimate,
    match_reason: item.match_reason,
    source: item.source,
    boundary: item.boundary,
    source_scale: item.source_scale,
    source_scale_label: item.source_scale_label,
    source_scale_range: item.source_scale_range,
    source_scale_note: item.source_scale_note,
    drainage_class: item.drainage_class,
    capability_class: item.capability_class,
    erosion_risk: item.erosion_risk,
    soil_landscape_id: item.soil_landscape_id,
    slope_class: item.slope_class,
    surface_texture_group: item.surface_texture_group,
    soil_summary: item.soil_summary,
  }))

export const fieldContextLayerStatus = (items: OfficialLayerStatus[]) =>
  items.slice(0, 6).map((item) => ({
    layer_id: item.layer_id,
    system: item.system,
    source_url: item.source_url,
    status: item.status,
    match_count: item.match_count,
    message: item.message,
  }))

export const primaryRegionalCandidate = (priors: GeoPriors | null): GeoPriorCandidate | null => {
  const candidates = (priors?.candidate_regions || []).filter(
    candidate => candidate.code && candidate.code.toUpperCase() !== 'UNKNOWN' && candidate.system.toLowerCase() !== 'unknown',
  )
  return candidates.find((candidate) => /soil/i.test(`${candidate.system} ${candidate.name} ${candidate.code}`)) || candidates[0] || null
}
