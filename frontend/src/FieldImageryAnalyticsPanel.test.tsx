import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FieldImageryAnalyticsPanel } from './FieldImageryAnalyticsPanel'

const apiGet = vi.hoisted(() => vi.fn())
const apiPost = vi.hoisted(() => vi.fn())
vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return { ...actual, apiGet, apiPost }
})

const polygon = { kind: 'polygon' as const, points: [{ lon: -113.61, lat: 53.3 }, { lon: -113.6, lat: 53.3 }, { lon: -113.6, lat: 53.31 }], acres: 1 }
const point = { kind: 'point' as const, point: { lon: -113.6, lat: 53.3 } }
const hash = 'a'.repeat(64)
const jobId = 'saved-job'
const previewPath = `/api/imagery-jobs/${jobId}/preview.png`

const receipt = {
  status: 'available', chip_hash: hash, geometry_hash: 'b'.repeat(64), process_version: 'hls-chip-v4-hls-radiometry-index-qa',
  provider_id: 'hls-s30-planetary-computer', scene_id: 'scene-1', source_native_grid: true,
  grid: { width: 4, height: 4, resolution_m: 30 },
  preview_url: previewPath, elapsed_seconds: 1.2, cog_transfer_bytes: null,
  source: {
    provider_id: 'hls-s30-planetary-computer', collection: 'hls2-s30', scene_id: 'scene-1', acquired_at: '2025-06-10T00:00:00Z',
    availability_at: '2025-06-11T00:00:00Z', scene_cloud_percent: 25, asset_ids: { B04: 'hls2-s30:scene-1:B04' },
  },
  qa: {
    field_area_m2: 10000, valid_area_m2: 8000, valid_area_fraction: 0.8, nodata_area_m2: 0,
    water_flag_area_m2: 0, index_undefined_area_m2_by_reason: {
      ndvi_negative_reflectance: 0, ndvi_nonpositive_denominator: 0, ndmi_negative_reflectance: 0, ndmi_nonpositive_denominator: 8000,
    },
    excluded_area_m2_by_reason: { cloud: 2000 }, overlap_note: 'QA reason areas may overlap; do not sum them',
  },
  zonal_stats: { NDVI: { mean: 0.53, min: 0.1, max: 0.8, area_m2: 8000 }, NDMI: { mean: null, min: null, max: null, area_m2: 0 } },
}

const pointReceipt = {
  ...receipt,
  process_version: 'hls-point-sample-v4-hls-radiometry-index-qa',
  grid: { crs: 'EPSG:32612', width: 1, height: 1, resolution_m: 30, resampling_method: 'nearest' },
  zonal_stats: { NDVI: { mean: 0.53, min: 0.53, max: 0.53, area_m2: 900 }, NDMI: { mean: null, min: null, max: null, area_m2: 0 } },
  sampling: {
    schema_version: 'imagery_sampling.v1', mode: 'point_pixel', support_kind: 'native_pixel',
    original_geometry: { type: 'Point', coordinates: [-113.6, 53.3] },
    footprint: { type: 'Polygon', coordinates: [[[-113.6003, 53.2999], [-113.5999, 53.2999], [-113.5999, 53.3002], [-113.6003, 53.3002], [-113.6003, 53.2999]]] },
    footprint_crs: 'EPSG:4326', sample_radius_m: null, native_resolution_m: 30,
    pixel_count: 1, valid_pixel_count: 1, positional_uncertainty_m: null, point_role: 'unspecified',
    area_basis: 'native_grid_projected_metres', edge_policy: 'containing_pixel_floor',
    limitation: 'A sampled pixel may include neighboring land cover; it is not a field boundary.',
  },
  qa: {
    sample_area_m2: 900, valid_area_m2: 900, valid_area_fraction: 1, nodata_area_m2: 0,
    water_flag_area_m2: 0, index_undefined_area_m2_by_reason: {
      ndvi_negative_reflectance: 0, ndvi_nonpositive_denominator: 0, ndmi_negative_reflectance: 0, ndmi_nonpositive_denominator: 900,
    },
    excluded_area_m2_by_reason: {}, overlap_note: 'QA reasons may overlap.',
  },
}

const bufferArea = Math.PI * 60 ** 2 * Math.sin(2 * Math.PI / 256) / (2 * Math.PI / 256)
const bufferReceipt = {
  ...pointReceipt,
  zonal_stats: { NDVI: { mean: 0.53, min: 0.1, max: 0.8, area_m2: 8000 }, NDMI: { mean: null, min: null, max: null, area_m2: 0 } },
  grid: { ...pointReceipt.grid, width: 4, height: 4 },
  sampling: { ...pointReceipt.sampling, mode: 'point_buffer', support_kind: 'point_buffer', sample_radius_m: 60, pixel_count: 16, valid_pixel_count: 12 },
  qa: { ...pointReceipt.qa, index_undefined_area_m2_by_reason: { ...pointReceipt.qa.index_undefined_area_m2_by_reason, ndmi_nonpositive_denominator: 8000 }, sample_area_m2: bufferArea, valid_area_m2: 8000, valid_area_fraction: 8000 / bufferArea, excluded_area_m2_by_reason: { cloud: bufferArea - 8000 } },
}

function supportAssessment(total: number, clear: number, ndvi: number, ndmi: number, supportKind = 'field_polygon') {
  const index = (valid: number) => ({
    valid_area_m2: valid, valid_fraction: valid / total,
    status: valid > 0 ? 'supported_pixels_only' : 'no_valid_index_support',
  })
  return {
    schema_version: 'imagery_support.v1', evidence_role: 'interpretation', support_kind: supportKind,
    support_area_m2: total, qa_clear_area_m2: clear, qa_clear_fraction: clear / total,
    index_support: { NDVI: index(ndvi), NDMI: index(ndmi) }, minimum_valid_fraction: null,
    coverage_admission: 'not_assessed', representativeness: 'not_assessed', field_action_authority: 'not_authorized',
    limitations: ['Index summaries describe supported pixels only.'],
  }
}

const defaultSelection = {
  providerId: 'hls-s30-planetary-computer',
  sceneId: 'scene-1',
  startDate: '2025-06-01',
  endDate: '2025-06-30',
}

function jobPayload(result: unknown, overrides: Record<string, unknown> = {}) {
  return {
    id: jobId,
    field_id: 'field-1',
    geometry_revision_id: 'polygon-1',
    status: 'completed',
    request: { provider_id: 'hls-s30-planetary-computer', scene_id: 'scene-1', start_date: '2025-06-01', end_date: '2025-06-30' },
    result,
    ...overrides,
  }
}

const objectUrl = vi.fn(() => 'blob:field-preview')
const revokeUrl = vi.fn()

beforeEach(() => {
  apiGet.mockReset()
  apiPost.mockReset()
  objectUrl.mockClear()
  revokeUrl.mockClear()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, headers: { get: () => 'image/png' }, blob: async () => new Blob(['png'], { type: 'image/png' }) }))
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: objectUrl })
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeUrl })
  document.cookie = 'agronomy_csrf=token123'
})

afterEach(() => { vi.unstubAllGlobals(); document.cookie = 'agronomy_csrf=; Max-Age=0' })

describe('FieldImageryAnalyticsPanel', () => {
  it('loads a retained failure without calling /imagery/analytics or /imagery/analyze', async () => {
    apiGet.mockResolvedValue(jobPayload(
      { status: 'unavailable', message: 'Synthetic retained processing failure' },
      { status: 'failed' },
    ))
    render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} />)
    expect(await screen.findByText('Synthetic retained processing failure')).toBeVisible()
    expect(apiGet).toHaveBeenCalledTimes(1)
    expect(apiGet).toHaveBeenCalledWith(`/api/imagery-jobs/${jobId}`)
    expect(apiPost).not.toHaveBeenCalled()
  })

  it('shows server-observed polygon indices and loads canonical job preview via CSRF fetch', async () => {
    apiGet.mockResolvedValue(jobPayload({
      ...receipt,
      support_assessment: supportAssessment(10000, 8000, 8000, 0),
    }))
    const view = render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} />)
    const result = await screen.findByRole('region', { name: 'Imagery analysis result' })
    expect(within(result).getByText('Observed indices for the saved field polygon.')).toBeInTheDocument()
    expect(within(result).getByText('0.530')).toBeInTheDocument()
    expect(within(result).getByText('80.0% of the field supports this index.')).toBeInTheDocument()
    expect(within(result).getByText('No valid pixels support this index.')).toBeInTheDocument()
    expect(await within(result).findByRole('img')).toHaveAttribute('src', 'blob:field-preview')
    expect(fetch).toHaveBeenCalledWith(previewPath, expect.objectContaining({ credentials: 'same-origin', headers: { 'X-CSRF-Token': 'token123' } }))
    view.unmount()
    expect(revokeUrl).toHaveBeenCalledWith('blob:field-preview')
  })

  it('rejects legacy /api/demo/fields preview URLs without fetching', async () => {
    apiGet.mockResolvedValue(jobPayload({
      ...receipt,
      preview_url: `/api/demo/fields/field-1/imagery/analyses/${hash}/preview.png`,
    }))
    render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} />)
    expect(await screen.findByText('Preview address did not match this field analysis.')).toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it.each([
    ['wrong spatial support', { support_kind: 'native_pixel' }],
    ['contradictory coverage', { qa_clear_fraction: 1 }],
    ['invented authority', { field_action_authority: 'authorized' }],
    ['invented threshold', { minimum_valid_fraction: 0.1 }],
    ['unknown schema', { schema_version: 'imagery_support.v2' }],
  ])('rejects %s before displaying observations or fetching a preview', async (_label, invalid) => {
    apiGet.mockResolvedValue(jobPayload({
      ...receipt,
      support_assessment: { ...supportAssessment(10000, 8000, 8000, 0), ...invalid },
    }))
    render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} />)
    expect(await screen.findByText(/response did not confirm the requested sampling area/)).toBeInTheDocument()
    expect(screen.queryByText('0.530')).not.toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it.each([
    ['nodata overlaps clear support', { ...receipt, qa: { ...receipt.qa, nodata_area_m2: 10000 } }],
    ['excess clear area', { ...receipt, qa: { ...receipt.qa, valid_area_m2: 15000, valid_area_fraction: 1.5 } }],
    ['unknown version', { ...receipt, process_version: 'hls-chip-v2' }],
    ['wrong provider', { ...receipt, provider_id: 'hls-l30-planetary-computer' }],
    ['out-of-range index', { ...receipt, zonal_stats: { ...receipt.zonal_stats, NDVI: { mean: 1.2, min: 1.2, max: 1.2, area_m2: 8000 } } }],
  ])('rejects invalid polygon receipt (%s) without displaying indices or preview', async (_label, invalid) => {
    apiGet.mockResolvedValue(jobPayload(invalid))
    render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} />)
    expect(await screen.findByText(/response did not confirm the requested sampling area/)).toBeInTheDocument()
    expect(screen.queryByText('0.530')).not.toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('validates buffered-point receipts and rejects mismatched sample radius', async () => {
    apiGet.mockResolvedValueOnce(jobPayload({
      ...bufferReceipt,
      support_assessment: supportAssessment(bufferArea, 8000, 8000, 0, 'point_buffer'),
    }, { geometry_revision_id: 'point-1' }))
    const { rerender } = render(
      <FieldImageryAnalyticsPanel
        fieldContextId="field-1"
        geometryKey="point-1"
        geometry={point}
        imageryReady
        retainedJobId={jobId}
        selection={{ ...defaultSelection, samplingMode: 'point_buffer', sampleRadiusM: 60 }}
      />,
    )
    const result = await screen.findByRole('region', { name: 'Imagery analysis result' })
    expect(within(result).getByText('Observed indices for the sampling area.')).toBeInTheDocument()
    expect(within(result).getByText('70.7% of the sample supports this index.')).toBeInTheDocument()

    apiGet.mockResolvedValueOnce(jobPayload(bufferReceipt, { geometry_revision_id: 'point-1' }))
    rerender(
      <FieldImageryAnalyticsPanel
        fieldContextId="field-1"
        geometryKey="point-1"
        geometry={point}
        imageryReady
        retainedJobId={jobId}
        selection={{ ...defaultSelection, samplingMode: 'point_buffer', sampleRadiusM: 90 }}
      />,
    )
    expect(await screen.findByText(/response did not confirm the requested sampling area/)).toBeInTheDocument()
  })

  it.each([
    ['storage_limit', /imagery storage limit or free-disk reserve has been reached/],
    ['storage_unavailable', /local imagery cache could not be verified or opened/],
  ])('shows typed %s failure without inventing observations', async (status, message) => {
    apiGet.mockResolvedValue(jobPayload({ status }))
    render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} />)
    const result = await screen.findByRole('region', { name: 'Imagery analysis result' })
    expect(within(result).getByRole('status')).toHaveTextContent(message)
    expect(within(result).queryByText('0.530')).not.toBeInTheDocument()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('allows cancelling an active running imagery job', async () => {
    apiGet.mockResolvedValue(jobPayload(null, { status: 'running' }))
    apiPost.mockResolvedValue({ status: 'cancelled' })
    const onJobChanged = vi.fn()
    render(<FieldImageryAnalyticsPanel fieldContextId="field-1" geometryKey="polygon-1" geometry={polygon} imageryReady retainedJobId={jobId} selection={defaultSelection} onJobChanged={onJobChanged} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel analysis' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith(`/api/imagery-jobs/${jobId}/cancel`, {}))
    expect(onJobChanged).toHaveBeenCalledOnce()
  })
})
