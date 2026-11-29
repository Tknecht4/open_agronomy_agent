import type { ShowFieldImage } from './ImageryMapPreview'
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { apiGet, apiPost, csrfHeaders } from './api'
import type { FieldGeometry } from './fieldGeometry'
import './FieldImageryAnalyticsPanel.css'
import ImageryMapPreview from './ImageryMapPreview'
import { displayDate, imagerySourceLabel } from './fieldLabels'
import { sourceStateLabel } from './FieldSourceSummary'

export type SamplingMode = 'field_polygon' | 'point_pixel' | 'point_buffer'
type AnalyticsAvailability = {
  status: 'ready' | 'not_configured' | 'worker_unavailable'; network_mode: string; worker?: { status: string; message?: string }
  providers?: Array<{ id: string; analysis: boolean; sampling_modes: SamplingMode[] }>
  sampling_modes?: SamplingMode[]; sample_radius_bounds_m?: { min: number; max: number }
}
type PointSampling = {
  schema_version: 'imagery_sampling.v1'; mode: 'point_pixel' | 'point_buffer'
  support_kind: 'native_pixel' | 'point_buffer'
  original_geometry: { type: 'Point'; coordinates: [number, number] }
  footprint: { type: 'Polygon'; coordinates: number[][][] }; footprint_crs: 'EPSG:4326'
  sample_radius_m: number | null; native_resolution_m: number
  pixel_count: number; valid_pixel_count: number; positional_uncertainty_m: null
  point_role: 'unspecified'; area_basis: 'native_grid_projected_metres'
  edge_policy: 'containing_pixel_floor'; limitation: string
}
type IndexStats = { mean?: number | null; min?: number | null; max?: number | null; area_m2?: number | null }
type IndexSupport = {
  valid_area_m2: number; valid_fraction: number
  status: 'supported_pixels_only' | 'no_valid_index_support'
}
type SupportAssessment = {
  schema_version: 'imagery_support.v1'; evidence_role: 'interpretation'
  support_kind: 'field_polygon' | 'native_pixel' | 'point_buffer'
  support_area_m2: number; qa_clear_area_m2: number; qa_clear_fraction: number
  index_support: { NDVI: IndexSupport; NDMI: IndexSupport }
  minimum_valid_fraction: null; coverage_admission: 'not_assessed'
  representativeness: 'not_assessed'; field_action_authority: 'not_authorized'
  limitations: string[]
}
export type AnalyticsReceipt = {
  status: 'available' | 'empty_valid_area' | 'empty_field_mask' | 'blocked_offline' | 'no_scene' | 'unavailable' | 'not_configured' | 'busy' | 'storage_limit' | 'storage_unavailable'
  provider_id?: string
  scene_id?: string | null
  source?: {
    provider_id?: string; collection?: string; scene_id?: string; acquired_at?: string
    availability_at?: string | null; scene_cloud_percent?: number | null
    asset_ids?: Record<string, string>; band_metadata?: Record<string, unknown>
  }
  qa?: {
    field_area_m2?: number | null; sample_area_m2?: number | null; valid_area_m2?: number | null; valid_area_fraction?: number | null
    excluded_area_m2_by_reason?: Record<string, number>; nodata_area_m2?: number | null; overlap_note?: string
    water_flag_area_m2?: number | null; index_undefined_area_m2_by_reason?: Record<string, number>
  }
  field_quality?: { field_cloud_fraction: number | null; field_cloud_status: string; main_exclusion: string | null }
  sampling?: PointSampling
  support_assessment?: SupportAssessment
  zonal_stats?: { NDVI?: IndexStats; NDMI?: IndexStats }
  grid?: { crs?: string; width?: number; height?: number; resolution_m?: number; resampling_method?: string }
  chip_hash?: string; geometry_hash?: string; process_version?: string; source_native_grid?: boolean
  process_spec?: Record<string, unknown>; limitations?: string[]
  elapsed_seconds?: number | null; cog_transfer_bytes?: number | null; cache_hit?: boolean
  preview_url?: string | null; message?: string; reason?: string
}

export type ImageryJob = {
  id: string; field_id: string; geometry_revision_id: string; current_geometry: boolean; status: string; created_at: string
  geometry: { type: string; coordinates: unknown }; request: { provider_id: string; scene_id?: string; start_date: string; end_date: string; sampling_mode?: SamplingMode; sample_radius_m?: number; series_job_id?: string }
  result: AnalyticsReceipt | null
}

const providers = [
  { id: 'hls-s30-planetary-computer', label: 'HLS Sentinel-2 (S30)' },
  { id: 'hls-l30-planetary-computer', label: 'HLS Landsat (L30)' },
  { id: 'sentinel2-c1-earth-search', label: 'Sentinel-2 C1 (20 m analysis)' },
] as const

function decimal(value: number | null | undefined, digits = 3): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : 'Unknown'
}

function area(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${Math.round(value).toLocaleString()} m²` : 'Unknown'
}

function errorText(cause: unknown): string {
  const text = cause instanceof Error ? cause.message : String(cause)
  const match = text.match(/^\d+:\s*(.*)$/s)
  if (!match) return text
  try {
    const parsed = JSON.parse(match[1]) as { detail?: string | { message?: string } }
    return typeof parsed.detail === 'string' ? parsed.detail : parsed.detail?.message || text
  } catch { return text }
}

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const record = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value)
const nonnegative = (value: unknown): value is number => finite(value) && value >= 0
const coordinate = (value: unknown): value is [number, number] => Array.isArray(value) && value.length === 2
  && finite(value[0]) && finite(value[1]) && Math.abs(value[0]) <= 180 && Math.abs(value[1]) <= 90

/** Linear, bounded point-in-polygon check; edges count as covered, hole interiors do not. */
function footprintCoversPoint(footprint: PointSampling['footprint'], point: [number, number]): boolean {
  if (footprint?.type !== 'Polygon' || !Array.isArray(footprint.coordinates)
    || !footprint.coordinates.length || footprint.coordinates.length > 64) return false
  let positions = 0
  const locations: Array<'inside' | 'outside' | 'edge'> = []
  for (const ring of footprint.coordinates) {
    if (!Array.isArray(ring) || ring.length < 4 || (positions += ring.length) > 1024
      || !ring.every(coordinate) || ring[0][0] !== ring[ring.length - 1][0] || ring[0][1] !== ring[ring.length - 1][1]) return false
    // Unwrap around the saved longitude, so a small sample crossing ±180° stays local.
    const local = ring.map(([lon, lat]) => [((lon - point[0] + 540) % 360) - 180, lat - point[1]])
    let inside = false
    let edge = false
    let twiceArea = 0
    for (let i = 0; i < local.length - 1; i += 1) {
      const [ax, ay] = local[i], [bx, by] = local[i + 1]
      const dx = bx - ax, dy = by - ay, lengthSquared = dx * dx + dy * dy
      const t = lengthSquared ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / lengthSquared)) : 0
      if ((ax + t * dx) ** 2 + (ay + t * dy) ** 2 <= 1e-18) edge = true
      if ((ay > 0) !== (by > 0) && ax - ay * dx / dy > 0) inside = !inside
      twiceArea += ax * by - bx * ay
    }
    if (Math.abs(twiceArea) < 1e-18) return false
    locations.push(edge ? 'edge' : inside ? 'inside' : 'outside')
  }
  return locations[0] !== 'outside' && !locations.slice(1).includes('inside')
}

function validIndexStats(stats: IndexStats | undefined, qaArea: number): boolean {
  if (!stats || !nonnegative(stats.area_m2) || stats.area_m2 > qaArea) return false
  if (stats.area_m2 === 0) return stats.mean === null && stats.min === null && stats.max === null
  if (!finite(stats.mean) || !finite(stats.min) || !finite(stats.max)
    || [stats.min, stats.mean, stats.max].some(value => Math.abs(value) > 1 + 1e-6)) return false
  // Native float32 weighted sums can drift just outside the observed extrema.
  const tolerance = 1e-6 * Math.max(1, Math.abs(stats.min), Math.abs(stats.mean), Math.abs(stats.max))
  return stats.min <= stats.mean + tolerance && stats.mean <= stats.max + tolerance
}

/** Serving interpretations must agree with the observed support they describe. */
function validSupportAssessment(receipt: AnalyticsReceipt): boolean {
  const assessment = receipt.support_assessment
  // Older servers can still supply a validated HLS receipt without this projection.
  if (assessment === undefined) return true
  const total = receipt.sampling ? receipt.qa?.sample_area_m2 : receipt.qa?.field_area_m2
  const clear = receipt.qa?.valid_area_m2
  if (!record(assessment) || !finite(total) || total <= 0 || !nonnegative(clear)
    || assessment.schema_version !== 'imagery_support.v1' || assessment.evidence_role !== 'interpretation'
    || assessment.support_kind !== (receipt.sampling?.support_kind ?? 'field_polygon')
    || assessment.minimum_valid_fraction !== null || assessment.coverage_admission !== 'not_assessed'
    || assessment.representativeness !== 'not_assessed' || assessment.field_action_authority !== 'not_authorized'
    || !Array.isArray(assessment.limitations) || assessment.limitations.length > 16
    || !assessment.limitations.every(value => typeof value === 'string' && value.length <= 2000)
    || !record(assessment.index_support)) return false
  const equalArea = (value: unknown, expected: number) => nonnegative(value) && Math.abs(value - expected) <= Math.max(1e-5, total * 1e-6)
  const equalFraction = (value: unknown, expected: number) => nonnegative(value) && value <= 1 && Math.abs(value - expected) <= 1e-6
  if (!equalArea(assessment.support_area_m2, total) || !equalArea(assessment.qa_clear_area_m2, clear)
    || !equalFraction(assessment.qa_clear_fraction, Math.min(1, clear / total))) return false
  for (const name of ['NDVI', 'NDMI'] as const) {
    const index = assessment.index_support[name], supported = receipt.zonal_stats?.[name]?.area_m2
    if (!record(index) || !nonnegative(supported) || !equalArea(index.valid_area_m2, supported)
      || !equalFraction(index.valid_fraction, Math.min(1, supported / total))
      || index.status !== (supported > 0 ? 'supported_pixels_only' : 'no_valid_index_support')) return false
  }
  return true
}

/** The current HLS contract is identical for field and point index support. */
function validHlsSupport(receipt: AnalyticsReceipt, point: boolean): boolean {
  const qa = receipt.qa, grid = receipt.grid
  if (!record(qa) || !record(grid) || receipt.source_native_grid !== true
    || receipt.process_version !== (point ? 'hls-point-sample-v4-hls-radiometry-index-qa' : 'hls-chip-v4-hls-radiometry-index-qa')
    || (!point && receipt.sampling !== undefined)
    || !Number.isSafeInteger(grid.width) || !Number.isSafeInteger(grid.height)
    || !finite(grid.width) || !finite(grid.height) || grid.width < 1 || grid.height < 1 || grid.width > 256 || grid.height > 256
    || grid.resolution_m !== 30) return false
  const total = point ? qa.sample_area_m2 : qa.field_area_m2
  const clear = qa.valid_area_m2, reasons = qa.index_undefined_area_m2_by_reason
  if ((point ? 'field_area_m2' in qa : 'sample_area_m2' in qa)
    || !nonnegative(total) || total <= 0 || total > grid.width * grid.height * 900 + 1e-3
    || !nonnegative(clear) || clear > total + 1e-5
    || !nonnegative(qa.valid_area_fraction) || qa.valid_area_fraction > 1
    || Math.abs(qa.valid_area_fraction - clear / total) > 1e-6
    || (receipt.status === 'empty_valid_area') !== (clear === 0)) return false
  const tolerance = Math.max(1e-5, total * 1e-6)
  const excludedArea = (value: unknown) => nonnegative(value) && value <= total - clear + tolerance
  const expected = ['ndvi_negative_reflectance', 'ndvi_nonpositive_denominator',
    'ndmi_negative_reflectance', 'ndmi_nonpositive_denominator']
  if (!nonnegative(qa.nodata_area_m2) || !excludedArea(qa.nodata_area_m2)
    || !nonnegative(qa.water_flag_area_m2) || qa.water_flag_area_m2 > total - qa.nodata_area_m2 + tolerance
    || !record(qa.excluded_area_m2_by_reason) || !Object.values(qa.excluded_area_m2_by_reason).every(excludedArea)
    || qa.nodata_area_m2 + Object.values(qa.excluded_area_m2_by_reason).reduce((sum, value) => sum + value, 0) < total - clear - tolerance
    || typeof qa.overlap_note !== 'string' || !record(reasons)
    || Object.keys(reasons).length !== expected.length
    || !expected.every(key => Object.prototype.hasOwnProperty.call(reasons, key)
      && nonnegative(reasons[key]) && reasons[key] <= clear + tolerance)) return false
  for (const name of ['NDVI', 'NDMI'] as const) {
    const stats = receipt.zonal_stats?.[name], prefix = name.toLowerCase()
    if (!validIndexStats(stats, clear + tolerance) || !nonnegative(stats?.area_m2)
      || Math.abs(stats.area_m2 + reasons[`${prefix}_negative_reflectance`]
        + reasons[`${prefix}_nonpositive_denominator`] - clear) > tolerance) return false
  }
  return true
}

/** A point result cannot inherit the legacy polygon interpretation. */
function validSentinelSupport(receipt: AnalyticsReceipt): boolean {
  const qa = receipt.qa, grid = receipt.grid, spec = receipt.process_spec
  if (!qa || !grid || !spec || receipt.source_native_grid !== false || receipt.process_version !== 'sentinel2-c1-l2a-chip-v2-native20m-source-qa'
    || grid.resolution_m !== 20 || !Number.isInteger(grid.width) || !Number.isInteger(grid.height) || !grid.width || !grid.height || grid.width > 256 || grid.height > 256
    || spec.cloud_buffer_m !== 60 || spec.edge_buffer_m !== 20 || spec.ndvi_nir_band !== 'B8A' || spec.ndmi_nir_band !== 'B8A') return false
  const total = qa.field_area_m2, clear = qa.valid_area_m2, fraction = qa.valid_area_fraction
  if (typeof total !== 'number' || !Number.isFinite(total) || total <= 0 || typeof clear !== 'number' || !Number.isFinite(clear) || clear < 0 || clear > total || typeof fraction !== 'number' || Math.abs(fraction - clear / total) > 1e-6) return false
  if ((receipt.status === 'empty_valid_area') !== (clear === 0)) return false
  return (['NDVI', 'NDMI'] as const).every(name => {
    const stats = receipt.zonal_stats?.[name]
    if (!stats || typeof stats.area_m2 !== 'number' || !Number.isFinite(stats.area_m2) || stats.area_m2 < 0 || stats.area_m2 > clear + 1e-3) return false
    const values = [stats.min, stats.mean, stats.max]
    return stats.area_m2 === 0 ? values.every(value => value == null) : values.every(value => typeof value === 'number' && Number.isFinite(value) && Math.abs(value) <= 1.000001) && stats.min! <= stats.mean! && stats.mean! <= stats.max!
  })
}

function validPointReceipt(receipt: AnalyticsReceipt, geometry: FieldGeometry, mode: SamplingMode, radius: number): boolean {
  const sample = receipt.sampling
  const qa = receipt.qa
  const grid = receipt.grid
  const areaTolerance = 1e-3
  if (geometry.kind !== 'point' || !sample || !qa || !grid || typeof qa !== 'object' || Array.isArray(qa) || sample.schema_version !== 'imagery_sampling.v1'
    || sample.mode !== mode || sample.support_kind !== (mode === 'point_pixel' ? 'native_pixel' : 'point_buffer')
    || sample.sample_radius_m !== (mode === 'point_buffer' ? radius : null)
    || sample.native_resolution_m !== 30 || sample.footprint_crs !== 'EPSG:4326'
    || sample.point_role !== 'unspecified' || sample.positional_uncertainty_m !== null
    || sample.area_basis !== 'native_grid_projected_metres' || sample.edge_policy !== 'containing_pixel_floor'
    || typeof sample.limitation !== 'string' || !sample.limitation.trim()
    || sample.original_geometry?.type !== 'Point' || !coordinate(sample.original_geometry.coordinates)
    || sample.original_geometry.coordinates[0] !== geometry.point.lon || sample.original_geometry.coordinates[1] !== geometry.point.lat
    || !footprintCoversPoint(sample.footprint, sample.original_geometry.coordinates)
    || !Number.isSafeInteger(grid.width) || !Number.isSafeInteger(grid.height)
    || !finite(grid.width) || !finite(grid.height) || grid.width < 1 || grid.height < 1 || grid.width > 256 || grid.height > 256
    || grid.resolution_m !== 30
    || !Number.isSafeInteger(sample.pixel_count) || sample.pixel_count < 1
    || !Number.isSafeInteger(sample.valid_pixel_count) || sample.valid_pixel_count < 0 || sample.valid_pixel_count > sample.pixel_count
    || sample.pixel_count > grid.width * grid.height
    || (mode === 'point_pixel' && (sample.pixel_count !== 1 || grid.width !== 1 || grid.height !== 1))
    || 'field_area_m2' in qa || !nonnegative(qa.sample_area_m2) || qa.sample_area_m2 <= 0
    || qa.sample_area_m2 > sample.pixel_count * 900 + areaTolerance
    || (mode === 'point_pixel' && Math.abs(qa.sample_area_m2 - 900) > areaTolerance)
    || (mode === 'point_buffer' && Math.abs(qa.sample_area_m2 - Math.PI * radius ** 2) > Math.max(areaTolerance, Math.PI * radius ** 2 * 2e-4))
    || !nonnegative(qa.valid_area_m2) || qa.valid_area_m2 > qa.sample_area_m2
    || qa.valid_area_m2 > sample.valid_pixel_count * 900 + areaTolerance
    || (mode === 'point_pixel' && Math.abs(qa.valid_area_m2 - sample.valid_pixel_count * 900) > areaTolerance)
    || (receipt.status === 'empty_valid_area' && (sample.valid_pixel_count !== 0 || qa.valid_area_m2 !== 0))
    || (receipt.status === 'available' && (sample.valid_pixel_count < 1 || qa.valid_area_m2 <= 0))
    || (sample.valid_pixel_count === 0) !== (qa.valid_area_m2 === 0)
    || (qa.valid_area_fraction !== null && finite(qa.valid_area_fraction) && Math.abs(qa.valid_area_fraction - qa.valid_area_m2 / qa.sample_area_m2) > 1e-6)
    || !nonnegative(qa.nodata_area_m2) || qa.nodata_area_m2 > qa.sample_area_m2
    || !(qa.valid_area_fraction === null || (nonnegative(qa.valid_area_fraction) && qa.valid_area_fraction <= 1))
    || !qa.excluded_area_m2_by_reason || typeof qa.excluded_area_m2_by_reason !== 'object' || Array.isArray(qa.excluded_area_m2_by_reason)
    || !Object.values(qa.excluded_area_m2_by_reason).every(nonnegative) || typeof qa.overlap_note !== 'string'
    || (qa.water_flag_area_m2 !== undefined && (!nonnegative(qa.water_flag_area_m2) || qa.water_flag_area_m2 > qa.sample_area_m2))
    || (qa.index_undefined_area_m2_by_reason !== undefined &&
      (typeof qa.index_undefined_area_m2_by_reason !== 'object' || Array.isArray(qa.index_undefined_area_m2_by_reason)
        || !Object.values(qa.index_undefined_area_m2_by_reason).every(value => nonnegative(value) && value <= qa.valid_area_m2!)))) return false
  return validHlsSupport(receipt, true)
}

function statusText(receipt: AnalyticsReceipt, mode: SamplingMode): string {
  if (receipt.status === 'available') return mode === 'point_pixel' ? 'Observed indices for the sampled pixel.'
    : mode === 'point_buffer' ? 'Observed indices for the sampling area.' : 'Observed indices for the saved field polygon.'
  if (receipt.status === 'empty_valid_area') return mode === 'point_pixel' ? 'The sampled pixel has no clear, valid observation after QA. Index values are unavailable.'
    : 'No clear, valid area remains after QA. Index values are unavailable.'
  if (receipt.status === 'empty_field_mask') return mode === 'field_polygon' ? 'The field polygon does not cover a usable pixel in this scene.' : 'No usable pixels intersect this sample in the scene.'
  if (receipt.status === 'blocked_offline') return 'Network access is off and no matching cached analysis is available.'
  if (receipt.status === 'no_scene') return 'No matching scene was found in this date window.'
  if (receipt.status === 'not_configured') return 'Optional imagery processing is not configured in this runtime.'
  if (receipt.status === 'busy') return 'Imagery processing is busy. Try again shortly.'
  if (receipt.status === 'storage_limit') return 'The imagery storage limit or free-disk reserve has been reached. Existing cached analyses remain available. Review local storage settings before requesting more imagery.'
  if (receipt.status === 'storage_unavailable') return 'The local imagery cache could not be verified or opened. No new imagery was fetched.'
  return receipt.message || receipt.reason || 'This scene could not be processed. No index value is available.'
}

function IndexValue({ name, stats, support, sample = false, singlePixel = false }: {
  name: 'NDVI' | 'NDMI'; stats?: IndexStats; support?: IndexSupport; sample?: boolean; singlePixel?: boolean
}) {
  return <div className="field-imagery-index">
    <strong>{name === 'NDVI' ? 'Vegetation index (NDVI)' : 'Moisture index (NDMI)'}</strong>
    <span className="field-imagery-index-value">{decimal(stats?.mean)}</span>
    <small>{singlePixel ? 'Sampled pixel' : `Mean of valid pixels · range ${decimal(stats?.min)} to ${decimal(stats?.max)}`} · valid area {area(stats?.area_m2)}</small>
    {support ? <small>{support.status === 'no_valid_index_support' ? 'No valid pixels support this index.'
      : `${(support.valid_fraction * 100).toFixed(1)}% of the ${sample ? 'sample' : 'field'} supports this index.`}</small> : null}
  </div>
}

export type ImagerySelection = { providerId: string; sceneId: string; startDate: string; endDate: string; samplingMode?: SamplingMode; sampleRadiusM?: number }

export function FieldImageryAnalyticsPanel({ fieldContextId, geometryKey, geometry, imageryReady, selection, embedded = false, retainedJobId, onJobChanged, onShowImage }: {
  fieldContextId: string
  geometryKey: string
  geometry: FieldGeometry
  imageryReady: boolean
  selection?: ImagerySelection
  embedded?: boolean
  onShowImage?: ShowFieldImage
  retainedJobId?: string
  onJobChanged?: () => void
}) {
  const [availabilityVersion, setAvailabilityVersion] = useState(0)
  const [availability, setAvailability] = useState<AnalyticsAvailability | null>(null)
  const [availabilityError, setAvailabilityError] = useState('')
  const [providerId, setProviderId] = useState<(typeof providers)[number]['id']>(providers[0].id)
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const radiusHelpId = useId()
  const [pointMode, setPointMode] = useState<'point_pixel' | 'point_buffer'>('point_pixel')
  const [radius, setRadius] = useState('')
  const point = geometry.kind === 'point'
  const mode: SamplingMode = point ? pointMode : 'field_polygon'
  const providerCapability = availability?.providers?.find(provider => provider.id === providerId)
  const modeSupported = providerCapability?.sampling_modes.includes(mode) === true && (!point || availability?.sampling_modes?.includes(mode) === true)
  const radiusBounds = availability?.sample_radius_bounds_m
  const radiusValid = mode !== 'point_buffer' || (radius.trim() !== '' && Number.isInteger(Number(radius))
    && Number(radius) >= Math.max(15, radiusBounds?.min ?? 15) && Number(radius) <= Math.min(1500, radiusBounds?.max ?? 1500))
  const canAnalyze = imageryReady && geometry.kind !== 'none' && availability?.status === 'ready' && providerCapability?.analysis === true && modeSupported && radiusValid
    && (mode !== 'point_buffer' || (radiusBounds?.min === 15 && radiusBounds?.max === 1500))
  const [jobId, setJobId] = useState(retainedJobId || '')
  const [jobStatus, setJobStatus] = useState('')
  const jobOperation = useRef(crypto.randomUUID())
  const [receipt, setReceipt] = useState<AnalyticsReceipt | null>(null)
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewState, setPreviewState] = useState('')
  const [busy, setBusy] = useState(false)
  const requestRef = useRef(0)
  const previewAbortRef = useRef<AbortController | null>(null)
  const objectUrlRef = useRef('')

  useEffect(() => {
    if (selection && providers.some(provider => provider.id === selection.providerId)) {
      setProviderId(selection.providerId as typeof providerId)
      setStartDate(selection.startDate); setEndDate(selection.endDate)
    }
  }, [selection?.providerId, selection?.sceneId, selection?.startDate, selection?.endDate])

  const clearPreview = (resetState = true) => {
    previewAbortRef.current?.abort()
    previewAbortRef.current = null
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
    objectUrlRef.current = ''
    if (resetState) { setPreviewUrl(''); setPreviewState('') }
  }

  useEffect(() => {
    let active = true
    setAvailability(null)
    setAvailabilityError('')
    void apiGet<AnalyticsAvailability>(`/api/fields/${encodeURIComponent(fieldContextId)}/imagery/analytics`)
      .then((result) => { if (active) setAvailability(result) })
      .catch((cause) => { if (active) setAvailabilityError(`Imagery availability could not be checked: ${errorText(cause)}`) })
    return () => { active = false }
  }, [fieldContextId, availabilityVersion])

  useEffect(() => { setPointMode(selection?.samplingMode === 'point_buffer' ? 'point_buffer' : 'point_pixel'); setRadius(selection?.sampleRadiusM ? String(selection.sampleRadiusM) : '') }, [fieldContextId, geometryKey, geometry.kind, selection?.samplingMode, selection?.sampleRadiusM])

  useEffect(() => {
    requestRef.current += 1
    clearPreview()
    setReceipt(null)
    setBusy(false)
    jobOperation.current = crypto.randomUUID()
    setJobId(retainedJobId || ''); setJobStatus('')
    return () => { requestRef.current += 1; clearPreview(false) }
  }, [fieldContextId, geometryKey, geometry.kind, imageryReady, mode, radius, providerId, startDate, endDate, selection?.sceneId])

  const loadPreview = async (result: AnalyticsReceipt, requestId: number) => {
    if (!result.preview_url || !result.chip_hash || !/^[0-9a-f]{64}$/.test(result.chip_hash)) return
    const expected = `/api/fields/${encodeURIComponent(fieldContextId)}/imagery/analyses/${result.chip_hash}/preview.png`
    const legacyExpected = `/api/demo/fields/${encodeURIComponent(fieldContextId)}/imagery/analyses/${result.chip_hash}/preview.png`
    const jobPreview = jobId ? `/api/imagery-jobs/${encodeURIComponent(jobId)}/preview.png` : ''
    if (result.preview_url !== expected && result.preview_url !== legacyExpected && result.preview_url !== jobPreview) {
      setPreviewState('Preview address did not match this field analysis.')
      return
    }
    const fetchUrl = result.preview_url === legacyExpected ? expected : result.preview_url
    const controller = new AbortController()
    previewAbortRef.current = controller
    setPreviewState('Loading authenticated preview…')
    try {
      const response = await fetch(fetchUrl, { headers: csrfHeaders(), credentials: 'same-origin', signal: controller.signal })
      if (!response.ok) throw new Error(response.status === 404 ? 'The saved image file is not available in this installation. The numerical result is retained; restore the imagery cache to view the image.' : `The image could not be loaded (HTTP ${response.status}). Try opening the analysis again.`)
      if (!response.headers.get('content-type')?.startsWith('image/png')) throw new Error('Preview response was not PNG.')
      const blob = await response.blob()
      if (!blob.size || blob.size > 2 * 1024 * 1024) throw new Error('Preview size is invalid.')
      if (requestId !== requestRef.current) return
      const objectUrl = URL.createObjectURL(blob)
      objectUrlRef.current = objectUrl
      setPreviewUrl(objectUrl)
      setPreviewState('')
    } catch (cause) {
      if (requestId === requestRef.current && !controller.signal.aborted) setPreviewState(errorText(cause))
    } finally {
      if (previewAbortRef.current === controller) previewAbortRef.current = null
    }
  }

  const acceptResult = (result: AnalyticsReceipt, requestId: number) => {
    if ((result.status === 'available' || result.status === 'empty_valid_area')
        && (result.provider_id !== providerId || result.source?.provider_id !== providerId
          || (selection && (result.scene_id !== selection.sceneId || result.source?.scene_id !== selection.sceneId))
          || (point ? !validPointReceipt(result, geometry, mode, Number(radius)) : !(providerId === 'sentinel2-c1-earth-search' ? validSentinelSupport(result) : validHlsSupport(result, false)))
          || !validSupportAssessment(result))) {
        setReceipt({ status: 'unavailable', message: 'The response did not confirm the requested sampling area. No indices or preview are shown. Try again.' })
        return
      }
      setReceipt(result)
      if (result.status === 'available' || result.status === 'empty_valid_area') void loadPreview(result, requestId)
  }

  useEffect(() => { if (retainedJobId) setJobId(retainedJobId) }, [retainedJobId])
  useEffect(() => {
    if (!jobId) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const requestId = requestRef.current
    const poll = async () => {
      try {
        const job = await apiGet<ImageryJob>(`/api/imagery-jobs/${encodeURIComponent(jobId)}`)
        if (!active || requestId !== requestRef.current) return
        if (job.field_id !== fieldContextId || job.geometry_revision_id !== geometryKey || job.request.provider_id !== providerId || (selection && job.request.scene_id !== selection.sceneId)) {
          setJobStatus('This analysis belongs to a different field, scene or boundary revision.'); setBusy(false); return
        }
        setJobStatus(job.status.replace(/_/g, ' '))
        if (['queued', 'running'].includes(job.status)) { setBusy(true); timer = setTimeout(poll, 1500) }
        else { setBusy(false); jobOperation.current = crypto.randomUUID(); if (job.result && job.status !== 'cancelled') acceptResult(job.result, requestId); onJobChanged?.() }
      } catch (cause) { if (active) { setBusy(false); setJobStatus(errorText(cause)) } }
    }
    void poll()
    return () => { active = false; clearTimeout(timer) }
  }, [jobId, fieldContextId, geometryKey, providerId, mode, radius, startDate, endDate])

  const analyze = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canAnalyze || !startDate || !endDate || endDate < startDate || busy) return
    const requestId = ++requestRef.current
    clearPreview()
    setReceipt(null)
    setBusy(true)
    try {
      const payload = {
        provider_id: providerId, start_date: startDate, end_date: endDate, buffer_m: 0,
        ...(selection ? { scene_id: selection.sceneId } : {}),
        ...(point ? { sampling_mode: mode, ...(mode === 'point_buffer' ? { sample_radius_m: Number(radius) } : {}) } : {}),
      }
      if (embedded) {
        const job = await apiPost<ImageryJob>(`/api/fields/${encodeURIComponent(fieldContextId)}/imagery-jobs`, { ...payload, operation_id: jobOperation.current, expected_geometry_revision_id: geometryKey })
        if (requestId === requestRef.current) { setJobId(job.id); setJobStatus(job.status); onJobChanged?.() }
        return
      }
      const result = await apiPost<AnalyticsReceipt>(`/api/fields/${encodeURIComponent(fieldContextId)}/imagery/analyze`, payload)
      if (requestId !== requestRef.current) return
      if (requestId === requestRef.current) acceptResult(result, requestId)

    } catch (cause) {
      if (requestId === requestRef.current) setReceipt({ status: 'unavailable', message: errorText(cause) })
    } finally {
      if (requestId === requestRef.current) setBusy(false)
    }
  }

  const resultMode = receipt?.sampling?.mode || mode
  const resultPoint = resultMode !== 'field_polygon'
  const pointSampling = resultPoint ? receipt?.sampling : undefined
  const previewSupport = resultMode === 'point_pixel' ? 'sampled pixel' : resultMode === 'point_buffer' ? 'sampling area' : 'saved field polygon'
  const resolution = receipt?.sampling?.native_resolution_m || receipt?.grid?.resolution_m || 30
  const transparency = resultPoint ? 'outside the sample, excluded by QA, or undefined index' : 'outside field, excluded by QA, or undefined index'

  const content = <>
    {!embedded ? <p>{retainedJobId ? '' : point ? 'Inspect one HLS scene at the saved location. A pixel or surrounding sample can include other land covers.' : 'Analyze one satellite scene over a saved field polygon.'} NDVI and NDMI are observations, not yield or diagnosis.</p> : null}
    {!imageryReady || geometry.kind === 'none' ? <p role="status">{geometry.kind === 'none' ? 'Add and save a location or boundary before analyzing imagery.' : retainedJobId ? 'This retained result uses its historical boundary. Select a new scene for the current field to run another analysis.' : 'Save the current location or boundary before analyzing imagery.'}</p> : null}
    {point && availability && !modeSupported ? <p role="status">Point sampling is not supported by this runtime.</p> : null}
    {availabilityError ? <p role="alert">{availabilityError}</p> : null}
    {!retainedJobId && availability?.status === 'worker_unavailable' ? <p role="status">{availability.worker?.message || 'The image worker is unavailable. Check its installation.'}<button type="button" onClick={() => setAvailabilityVersion(v => v + 1)}>Check imagery setup again</button></p> : null}
    {!embedded && !retainedJobId && availability?.status === 'not_configured' ? <p role="status">Optional imagery processing is not installed in this runtime.</p> : null}
    {!retainedJobId && availability?.status === 'ready' && (!providerCapability?.analysis || !modeSupported) ? <p role="status">Processing this provider and sampling mode is unavailable in the current installation. Scene discovery and retained results remain separate capabilities.</p> : null}
    {!embedded && !retainedJobId && availability?.network_mode === 'online' ? <p>{point ? 'Online analysis sends the saved location and selected dates to Microsoft Planetary Computer to find scenes, then requests imagery covering the sample.' : 'Online analysis sends the saved polygon and dates to the selected public imagery catalog: Earth Search for Sentinel-2 C1, or Microsoft Planetary Computer for HLS.'} No account is required.</p> : null}
    {availability?.network_mode === 'offline' ? <p role="status">Network access is off. An exact cached analysis may still be available.</p> : null}
    {!retainedJobId ? <form onSubmit={(event) => void analyze(event)}>
      {point ? <div className="field-imagery-sampling"><label>Sample<select disabled={Boolean(retainedJobId) || busy} value={pointMode} onChange={event => {
        const next = event.target.value as 'point_pixel' | 'point_buffer'
        setPointMode(next)
        if (next === 'point_buffer' && !radius) setRadius('60')
      }}><option value="point_pixel">Pixel at location</option><option value="point_buffer" disabled={!availability?.sampling_modes?.includes('point_buffer')}>Area around location</option></select></label>
      {mode === 'point_buffer' ? <label>Radius (m)<input aria-label="Radius (m)" aria-describedby={radiusHelpId} disabled={Boolean(retainedJobId) || busy} type="number" min="15" max="1500" step="1" value={radius} onChange={event => setRadius(event.target.value)} required /><small id={radiusHelpId}>15–1,500 m · sampling area, not field size</small></label> : null}</div> : null}
      {!selection ? <><label>Imagery source<select disabled={busy} value={providerId} onChange={(event) => setProviderId(event.target.value as typeof providerId)}>{providers.map((provider) => <option key={provider.id} value={provider.id}>{provider.label}</option>)}</select></label>
      <div className="field-imagery-dates">
        <label>Acquired from<input type="date" disabled={Boolean(selection) || busy} value={startDate} onChange={(event) => setStartDate(event.target.value)} required /></label>
        <label>Acquired through<input type="date" disabled={Boolean(selection) || busy} value={endDate} onChange={(event) => setEndDate(event.target.value)} required /></label>
      </div></> : null}
      <button type="submit" disabled={!canAnalyze || !startDate || !endDate || endDate < startDate || busy}>{busy ? 'Analyzing…' : 'Analyze scene'}</button>
    </form> : null}
    {jobStatus && (jobStatus !== 'completed' || !embedded) ? <p role="status">Image analysis: {jobStatus === 'completed' ? receipt?.status === 'empty_valid_area' ? 'No usable pixels' : 'Ready' : sourceStateLabel(jobStatus)}.{busy ? ' You can leave this page and reopen the analysis from history.' : ''}{busy && jobId ? <button type="button" onClick={() => { void apiPost(`/api/imagery-jobs/${jobId}/cancel`, {}).then(() => { setBusy(false); setJobStatus('cancelled'); onJobChanged?.() }).catch(cause => setJobStatus(errorText(cause))) }}>Cancel analysis</button> : null}</p> : null}
    {receipt ? <section className="field-imagery-result" aria-label="Imagery analysis result">
      <p role="status">{statusText(receipt, resultMode)}</p>
      {receipt.source ? <div className="field-imagery-source">
        <strong>{imagerySourceLabel(receipt.source.provider_id || receipt.provider_id || receipt.source.collection || '', 'Satellite image')} · {displayDate(receipt.source.acquired_at)}</strong>

        <span>Scene cloud {receipt.source.scene_cloud_percent == null ? 'unknown' : `${decimal(receipt.source.scene_cloud_percent, 1)}%`} · {resultPoint ? 'usable sample coverage' : 'usable field coverage'} {receipt.qa?.valid_area_fraction == null ? 'unknown' : `${(receipt.qa.valid_area_fraction * 100).toFixed(1)}%`}</span>
        {embedded && receipt.field_quality ? <span>{receipt.field_quality.field_cloud_fraction !== null
          ? `${(receipt.field_quality.field_cloud_fraction * 100).toFixed(1)}% cloud over ${resultPoint ? 'sample' : 'field'}`
          : receipt.field_quality.field_cloud_status === 'detected' ? 'Cloud detected in the observed area' : 'Field cloud unavailable'}
          {receipt.status === 'empty_valid_area' && receipt.field_quality.main_exclusion ? ` · ${receipt.field_quality.main_exclusion}` : ''}</span> : null}
      </div> : null}
      {!embedded && receipt.qa ? <details open className="field-imagery-qa"><summary>Coverage details</summary>
        <span>{resultPoint ? `Sample area ${area(receipt.qa.sample_area_m2)}` : `Field area ${area(receipt.qa.field_area_m2)}`}</span><span>Area passing quality checks {area(receipt.qa.valid_area_m2)}</span>
        {pointSampling ? <span>{pointSampling.valid_pixel_count} of {pointSampling.pixel_count} sample pixels pass QA · {pointSampling.native_resolution_m} m source pixels</span> : null}
        <span>Area with missing data {area(receipt.qa.nodata_area_m2)}</span>
        {receipt.qa.water_flag_area_m2 !== undefined ? <span>Water flagged area {area(receipt.qa.water_flag_area_m2)} · retained in QA clear area when otherwise valid</span> : null}
        {receipt.qa.excluded_area_m2_by_reason ? <details><summary>Excluded pixels</summary><ul>{Object.entries(receipt.qa.excluded_area_m2_by_reason).map(([reason, value]) => <li key={reason}>{reason.replace(/_/g, ' ')}: {area(value)}</li>)}</ul><small>{receipt.qa.overlap_note || 'QA reasons may overlap.'}</small></details> : null}
        {receipt.provider_id !== 'sentinel2-c1-earth-search' && receipt.qa.index_undefined_area_m2_by_reason && Object.values(receipt.qa.index_undefined_area_m2_by_reason).some(value => value > 0) ? <details><summary>Index support limits</summary><ul>{Object.entries(receipt.qa.index_undefined_area_m2_by_reason).filter(([, value]) => value > 0).map(([reason, value]) => <li key={reason}>{reason.replace(/_/g, ' ')}: {area(value)}</li>)}</ul><small>Negative reflectance or a near-zero band sum can make an index undefined even where scene QA is clear.</small></details> : null}
      </details> : null}
      {pointSampling ? <p className="field-imagery-sampling-note">{pointSampling.limitation}</p> : null}
      {receipt.zonal_stats && (!embedded || receipt.status === 'available') ? <><div className="field-imagery-indices"><IndexValue name="NDVI" stats={receipt.zonal_stats.NDVI} support={receipt.support_assessment?.index_support.NDVI} sample={resultPoint} singlePixel={resultMode === 'point_pixel'} /><IndexValue name="NDMI" stats={receipt.zonal_stats.NDMI} support={receipt.support_assessment?.index_support.NDMI} sample={resultPoint} singlePixel={resultMode === 'point_pixel'} /></div>
      {!embedded ? <p className="field-imagery-sampling-note">These summaries describe valid pixels only. This scene has not been assessed for representative crop conditions. A field decision needs other evidence.</p> : null}
      {!embedded && receipt.support_assessment ? <p className="field-imagery-sampling-note">Coverage is shown; no minimum coverage rule has been applied. Scene cloud percentage describes the whole scene, rather than valid coverage of this {resultPoint ? 'sample' : 'field'}.</p> : null}</> : null}
      <div className="field-imagery-visuals">{previewUrl && !onShowImage && (!embedded || receipt.status === 'available') ? <figure><img src={previewUrl} alt={`Observed NDVI in the ${previewSupport}; transparent pixels are ${transparency}`} />
        <figcaption>{resultPoint ? `NDVI ${previewSupport} preview` : 'Field-only NDVI display preview'}, enlarged for inspection from {resolution} m source pixels. {resultPoint ? 'The sample may include neighboring land cover. ' : ''}Transparent pixels are {transparency}. Numerical results come from the server receipt.</figcaption>
        <div className="field-imagery-legend" aria-label="NDVI preview color scale">
          <div className="field-imagery-legend-ramp" aria-hidden="true" />
          <div className="field-imagery-legend-labels"><span>−1</span><span>0</span><span>+1</span></div>
          <span className="field-imagery-legend-missing"><i aria-hidden="true" />Transparent: {transparency}</span>
        </div>
      </figure> : null}
      {previewState ? <p role="status">{previewState}</p> : null}
      {jobId && receipt.chip_hash && receipt.status === 'available' && typeof receipt.zonal_stats?.NDVI?.mean === 'number' ? <ImageryMapPreview key={`${jobId}:${receipt.chip_hash}`} jobId={jobId} chipHash={receipt.chip_hash} geometry={geometry} geometryKey={geometryKey} acquiredAt={receipt.source?.acquired_at || ''} allowNetwork={availability?.network_mode === 'online'} onShowImage={onShowImage} /> : null}</div>
      {!embedded && receipt.source ? <details className="field-imagery-provenance"><summary>Source and processing details</summary>
        <dl>
          {pointSampling ? <><div><dt>Sample</dt><dd>{pointSampling.mode === 'point_pixel' ? 'Containing native pixel' : `${pointSampling.sample_radius_m} m radius around location`} · {pointSampling.support_kind.replace(/_/g, ' ')}</dd></div>
          <div><dt>Saved point</dt><dd>{pointSampling.original_geometry.coordinates[1]}, {pointSampling.original_geometry.coordinates[0]}</dd></div>
          <div><dt>Position accuracy</dt><dd>Unknown · location role unspecified</dd></div></> : null}
          <div><dt>Provider</dt><dd>{imagerySourceLabel(receipt.source.provider_id || receipt.provider_id || '')}</dd></div><div><dt>Image identifier</dt><dd>{receipt.source.scene_id || receipt.scene_id || 'Unknown'}</dd></div>
          <div><dt>Published</dt><dd>{displayDate(receipt.source.availability_at, true)}</dd></div>
          <div><dt>Grid</dt><dd>{receipt.grid?.crs || 'unknown'} · {receipt.grid?.width ?? '?'} × {receipt.grid?.height ?? '?'} pixels · {receipt.grid?.resampling_method || 'method unknown'}</dd></div>
        </dl>
        {receipt.source.asset_ids ? <ul>{Object.entries(receipt.source.asset_ids).map(([band, id]) => <li key={band}>{band}: {id}</li>)}</ul> : null}
      {receipt.limitations ? <ul>{receipt.limitations.map(limit => <li key={limit}>{limit}</li>)}</ul> : null}
      {receipt.chip_hash ? <small>Chip {receipt.chip_hash.slice(0, 12)} · geometry {receipt.geometry_hash?.slice(0, 12) || 'unknown'} · {receipt.process_version || 'version unknown'}{receipt.cache_hit ? ' · cached' : ''}</small> : null}
      {receipt.elapsed_seconds != null ? <small>Processing {decimal(receipt.elapsed_seconds, 1)} s · COG transfer {receipt.cog_transfer_bytes == null ? 'unknown' : `${Math.round(receipt.cog_transfer_bytes).toLocaleString()} bytes`}</small> : null}
      </details> : null}

    </section> : null}
  </>
  return embedded ? <div className="field-imagery-analytics field-imagery-embedded">{content}</div>
    : <details className="workspace-disclosure field-imagery-analytics"><summary>Observed satellite indices</summary>{content}</details>
}

export default FieldImageryAnalyticsPanel
