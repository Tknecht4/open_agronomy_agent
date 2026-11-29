import type { ShowFieldImage } from './ImageryMapPreview'
import { useEffect, useRef, useState } from 'react'
import { apiGet, apiPost, csrfHeaders } from './api'
import type { FieldGeometry } from './fieldGeometry'
import './FieldImageryAnalyticsPanel.css'
import ImageryMapPreview from './ImageryMapPreview'
import { displayDate, imagerySourceLabel } from './fieldLabels'
import { sourceStateLabel } from './FieldSourceSummary'

export type SamplingMode = 'field_polygon' | 'point_pixel' | 'point_buffer'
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
  const tolerance = 1e-6 * Math.max(1, Math.abs(stats.min), Math.abs(stats.mean), Math.abs(stats.max))
  return stats.min <= stats.mean + tolerance && stats.mean <= stats.max + tolerance
}

/** Serving interpretations must agree with the observed support they describe. */
function validSupportAssessment(receipt: AnalyticsReceipt): boolean {
  const assessment = receipt.support_assessment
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

export function FieldImageryAnalyticsPanel({
  fieldContextId,
  geometryKey,
  geometry,
  imageryReady,
  allowNetwork = false,
  selection,
  retainedJobId,
  onJobChanged,
  onShowImage,
}: {
  fieldContextId: string
  geometryKey: string
  geometry: FieldGeometry
  imageryReady: boolean
  allowNetwork?: boolean
  selection: ImagerySelection
  retainedJobId: string
  onShowImage?: ShowFieldImage
  onJobChanged?: () => void
}) {
  const providerId = selection.providerId
  const point = geometry.kind === 'point'
  const mode: SamplingMode = point ? (selection.samplingMode === 'point_buffer' ? 'point_buffer' : 'point_pixel') : 'field_polygon'
  const radius = selection.sampleRadiusM ?? 0
  const [jobStatus, setJobStatus] = useState('')
  const [receipt, setReceipt] = useState<AnalyticsReceipt | null>(null)
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewState, setPreviewState] = useState('')
  const [busy, setBusy] = useState(false)
  const requestRef = useRef(0)
  const previewAbortRef = useRef<AbortController | null>(null)
  const objectUrlRef = useRef('')

  const clearPreview = (resetState = true) => {
    previewAbortRef.current?.abort()
    previewAbortRef.current = null
    if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current)
    objectUrlRef.current = ''
    if (resetState) { setPreviewUrl(''); setPreviewState('') }
  }

  const loadPreview = async (result: AnalyticsReceipt, requestId: number) => {
    if (!result.preview_url || !result.chip_hash || !/^[0-9a-f]{64}$/.test(result.chip_hash)) return
    const jobPreview = `/api/imagery-jobs/${encodeURIComponent(retainedJobId)}/preview.png`
    if (result.preview_url !== jobPreview) {
      setPreviewState('Preview address did not match this field analysis.')
      return
    }
    const controller = new AbortController()
    previewAbortRef.current = controller
    setPreviewState('Loading preview…')
    try {
      const response = await fetch(jobPreview, { headers: csrfHeaders(), credentials: 'same-origin', signal: controller.signal })
      if (!response.ok) throw new Error(response.status === 404 ? 'The saved image file is not available in this installation. The numerical result is retained.' : `The image could not be loaded (HTTP ${response.status}).`)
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
        || (selection.sceneId && (result.scene_id !== selection.sceneId || result.source?.scene_id !== selection.sceneId))
        || (point ? !validPointReceipt(result, geometry, mode, radius) : !(providerId === 'sentinel2-c1-earth-search' ? validSentinelSupport(result) : validHlsSupport(result, false)))
        || !validSupportAssessment(result))) {
      setReceipt({ status: 'unavailable', message: 'The response did not confirm the requested sampling area. No indices or preview are shown.' })
      return
    }
    setReceipt(result)
    if (result.status === 'available' && !onShowImage) void loadPreview(result, requestId)
  }

  useEffect(() => {
    if (!retainedJobId) return
    let active = true
    let timer: ReturnType<typeof setTimeout>
    const requestId = ++requestRef.current
    clearPreview()
    setReceipt(null)
    setJobStatus('')
    setBusy(false)
    const poll = async () => {
      try {
        const job = await apiGet<ImageryJob>(`/api/imagery-jobs/${encodeURIComponent(retainedJobId)}`)
        if (!active || requestId !== requestRef.current) return
        if (job.field_id !== fieldContextId || job.geometry_revision_id !== geometryKey || job.request.provider_id !== providerId || (selection.sceneId && job.request.scene_id !== selection.sceneId)) {
          setJobStatus('This analysis belongs to a different field, scene or boundary revision.'); setBusy(false); return
        }
        setJobStatus(job.status.replace(/_/g, ' '))
        if (['queued', 'running'].includes(job.status)) { setBusy(true); timer = setTimeout(poll, 1500) }
        else { setBusy(false); if (job.result && job.status !== 'cancelled') acceptResult(job.result, requestId); onJobChanged?.() }
      } catch (cause) { if (active) { setBusy(false); setJobStatus(errorText(cause)) } }
    }
    void poll()
    return () => { active = false; clearTimeout(timer); requestRef.current += 1; clearPreview(false) }
  }, [retainedJobId, fieldContextId, geometryKey, providerId, mode, radius, selection.sceneId])

  const resultMode = receipt?.sampling?.mode || mode
  const resultPoint = resultMode !== 'field_polygon'
  const pointSampling = resultPoint ? receipt?.sampling : undefined
  const previewSupport = resultMode === 'point_pixel' ? 'sampled pixel' : resultMode === 'point_buffer' ? 'sampling area' : 'saved field polygon'
  const resolution = receipt?.sampling?.native_resolution_m || receipt?.grid?.resolution_m || 30
  const transparency = resultPoint ? 'outside the sample, excluded by QA, or undefined index' : 'outside field, excluded by QA, or undefined index'

  return <div className="field-imagery-analytics field-imagery-embedded">
    {!imageryReady || geometry.kind === 'none' ? <p role="status">{geometry.kind === 'none' ? 'Add and save a boundary before analyzing imagery.' : 'This saved result uses an earlier field boundary.'}</p> : null}
    {jobStatus && jobStatus !== 'completed' ? <p role="status">Image analysis: {sourceStateLabel(jobStatus)}.{busy ? ' You can leave this page and reopen the analysis from history.' : ''}{busy ? <button type="button" onClick={() => { void apiPost(`/api/imagery-jobs/${encodeURIComponent(retainedJobId)}/cancel`, {}).then(() => { setBusy(false); setJobStatus('cancelled'); onJobChanged?.() }).catch(cause => setJobStatus(errorText(cause))) }}>Cancel analysis</button> : null}</p> : null}
    {receipt ? <section className="field-imagery-result" aria-label="Imagery analysis result">
      <p role="status">{statusText(receipt, resultMode)}</p>
      {receipt.source ? <div className="field-imagery-source">
        <strong>{imagerySourceLabel(receipt.source.provider_id || receipt.provider_id || receipt.source.collection || '', 'Satellite image')} · {displayDate(receipt.source.acquired_at)}</strong>
        <span>Scene cloud {receipt.source.scene_cloud_percent == null ? 'unknown' : `${decimal(receipt.source.scene_cloud_percent, 1)}%`} · {resultPoint ? 'usable sample coverage' : 'usable field coverage'} {receipt.qa?.valid_area_fraction == null ? 'unknown' : `${(receipt.qa.valid_area_fraction * 100).toFixed(1)}%`}</span>
        {receipt.field_quality ? <span>{receipt.field_quality.field_cloud_fraction !== null
          ? `${(receipt.field_quality.field_cloud_fraction * 100).toFixed(1)}% cloud over ${resultPoint ? 'sample' : 'field'}`
          : receipt.field_quality.field_cloud_status === 'detected' ? 'Cloud detected in the observed area' : 'Field cloud unavailable'}
          {receipt.status === 'empty_valid_area' && receipt.field_quality.main_exclusion ? ` · ${receipt.field_quality.main_exclusion}` : ''}</span> : null}
      </div> : null}
      {pointSampling ? <p className="field-imagery-sampling-note">{pointSampling.limitation}</p> : null}
      {receipt.zonal_stats && receipt.status === 'available' ? <div className="field-imagery-indices"><IndexValue name="NDVI" stats={receipt.zonal_stats.NDVI} support={receipt.support_assessment?.index_support.NDVI} sample={resultPoint} singlePixel={resultMode === 'point_pixel'} /><IndexValue name="NDMI" stats={receipt.zonal_stats.NDMI} support={receipt.support_assessment?.index_support.NDMI} sample={resultPoint} singlePixel={resultMode === 'point_pixel'} /></div> : null}
      <div className="field-imagery-visuals">{previewUrl && !onShowImage && receipt.status === 'available' ? <figure><img src={previewUrl} alt={`Observed NDVI in the ${previewSupport}; transparent pixels are ${transparency}`} />
        <figcaption>{resultPoint ? `NDVI ${previewSupport} preview` : 'Field NDVI preview'} ({resolution} m pixels). Transparent pixels are {transparency}.</figcaption>
        <div className="field-imagery-legend" aria-label="NDVI preview color scale">
          <div className="field-imagery-legend-ramp" aria-hidden="true" />
          <div className="field-imagery-legend-labels"><span>−1</span><span>0</span><span>+1</span></div>
          <span className="field-imagery-legend-missing"><i aria-hidden="true" />Transparent: {transparency}</span>
        </div>
      </figure> : null}
      {previewState ? <p role="status">{previewState}</p> : null}
      {retainedJobId && receipt.chip_hash && receipt.status === 'available' && typeof receipt.zonal_stats?.NDVI?.mean === 'number' ? <ImageryMapPreview key={`${retainedJobId}:${receipt.chip_hash}`} jobId={retainedJobId} chipHash={receipt.chip_hash} geometry={geometry} geometryKey={geometryKey} acquiredAt={receipt.source?.acquired_at || ''} allowNetwork={allowNetwork} onShowImage={onShowImage} /> : null}</div>
    </section> : null}
  </div>
}

export default FieldImageryAnalyticsPanel
