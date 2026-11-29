import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { FieldBoundaryTechnicalDetails, FieldRegionalRecord } from './FieldTechnicalDetails'
import type { FieldSummary } from './farmTypes'

const sampleField = (): FieldSummary => ({
  id: 'field-1',
  name: 'North Quarter',
  farm_id: 'farm-1',
  assignment_revision: 1,
  season: 2026,
  crop: 'Canola',
  crop_status: 'confirmed',
  season_revision: 1,
  legacy_undated_crop: null,
  geometry: { kind: 'point', point: { lat: 52.1, lon: -106.6 } },
  geometry_revision_id: 'rev-1',
  geometry_sha256: 'a'.repeat(64),
  geometry_status: 'point',
  boundary_area_m2: null,
  boundary_perimeter_m: null,
  record_count: 0,
  last_record_at: null,
  updated_at: '2026-11-20T00:00:00Z',
  country: 'CA',
  mapped_location: { status: 'matched', label: 'Saskatchewan, CA', province_state: 'SK', country: 'CA' },
  boundary_import: {
    validity: 'bound',
    import_receipt: { filename: 'north-quarter.geojson' },
    coordinate_reference: { source_crs: 'EPSG:4326' },
    selected_feature: { label: 'Parcel 1' },
  },
  seasons: [],
  geometry_revisions: [
    { id: 'rev-2', geometry_sha256: 'b'.repeat(64), supersedes_id: 'rev-1', created_at: '2026-11-21T12:00:00Z' },
    { id: 'rev-1', geometry_sha256: 'a'.repeat(64), supersedes_id: null, created_at: '2026-11-20T12:00:00Z' },
  ],
  public_context: {
    role: 'regional_prior',
    freshness: 'saved',
    lineage: { fetched_at: '2026-11-21T12:05:00Z' },
    regional: {
      disclaimer: 'Regional screening context only.',
      regional_intersections: [
        { layer_id: 'sk_detailed_soil', system: 'SKSIS', code: 'Weyburn', name: 'Weyburn Loam', source_scale_label: '1:100,000', drainage_class: 'Well drained' },
      ],
    },
  },
  source_status: {},
})

describe('FieldTechnicalDetails', () => {
  it('renders readable boundary, import, and revision facts without raw JSON or hashes', () => {
    const { container } = render(<FieldBoundaryTechnicalDetails field={sampleField()} />)
    expect(container.querySelector('pre')).toBeNull()
    expect(screen.getByText('Saskatchewan, CA')).toBeVisible()
    expect(screen.getByText('north-quarter.geojson')).toBeVisible()
    expect(screen.getByText(/EPSG:4326/)).toBeVisible()
    expect(screen.getByText('Current boundary')).toBeVisible()
    expect(screen.queryByText('bbbbbbbbbbbb')).not.toBeInTheDocument()
  })

  it('renders readable regional context matches without raw JSON or jargon', () => {
    const field = sampleField()
    const { container } = render(<FieldRegionalRecord publicContext={field.public_context} />)
    expect(container.querySelector('pre')).toBeNull()
    expect(screen.getByText('Weyburn Loam')).toBeVisible()
    expect(screen.getByText(/Drainage: Well drained/)).toBeVisible()
    expect(screen.queryByText('Evidence role')).not.toBeInTheDocument()
  })
})
