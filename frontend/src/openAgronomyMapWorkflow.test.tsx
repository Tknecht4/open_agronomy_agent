import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { StrictMode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { OpenAgronomyApp } from './OpenAgronomyApp'
import { PHASE6_CHAT_DRAFT_STORAGE_KEY } from './offlineDrafts'
import { PHASE6_OFFLINE_STORAGE_QUARANTINE_KEY } from './offlineStorageRepair'
import type { TurnReadiness } from './turnReadiness'
import type { Turn, TurnExecutionStageReceipt } from './types'

vi.mock('./fieldGeometry', async () => {
  const actual = await vi.importActual<typeof import('./fieldGeometry')>('./fieldGeometry')
  return {
    ...actual,
    estimatePolygonAcres: (points: Array<{ lat: number; lon: number }>): number => points.length * 12.5,
  }
})

vi.mock('./LeafletFieldMap', async () => {
  const React = await import('react')
  return {
    LeafletFieldMap: ({
      geometry,
      onGeometryChange,
      onStatusChange,
      onManageDataPacks,
    }: {
      geometry: { kind: string; point?: { lon: number }; points?: Array<{ lon: number }> }
      onGeometryChange?: (geometry: unknown) => void
      onStatusChange?: (status: string) => void
      onManageDataPacks?: () => void
    }) =>
      React.createElement(
        'div',
        {
          'data-testid': 'mock-leaflet-map',
          'data-geometry-kind': geometry.kind,
          'data-point-count': geometry.points?.length || 0,
          'data-first-lon': geometry.kind === 'polygon' ? geometry.points?.[0]?.lon : geometry.point?.lon || '',
        },
        React.createElement('span', null, 'mock map'),
        React.createElement(
          'button',
          {
            type: 'button',
            onClick: () => {
              onGeometryChange?.({
                kind: 'polygon',
                points: [
                  { lat: 42.08, lon: -93.68 },
                  { lat: 42.08, lon: -93.66 },
                  { lat: 42.1, lon: -93.66 },
                  { lat: 42.1, lon: -93.68 },
                ],
                acres: 50,
              })
              onStatusChange?.('Drawn boundary ready for intersection.')
            },
          },
          'Mock draw boundary',
        ),
        React.createElement(
          'button',
          {
            type: 'button',
            onClick: () => {
              onGeometryChange?.({ kind: 'point', point: { lat: 42.02, lon: -93.72 } })
              onStatusChange?.('Point ready for intersection.')
            },
          },
          'Mock drop point',
        ),
        onManageDataPacks
          ? React.createElement(
            'button',
            { type: 'button', onClick: () => onManageDataPacks() },
            'Mock manage data packs',
          )
          : null,
      ),
  }
})

const createTestStorage = (): Storage => {
  const values = new Map<string, string>()
  return new Proxy({
    get length() {
      return values.size
    },
    clear: () => values.clear(),
    getItem: (key: string) => values.get(key) ?? null,
    key: (index: number) => Array.from(values.keys())[index] ?? null,
    removeItem: (key: string) => values.delete(key),
    setItem: (key: string, value: string) => values.set(key, String(value)),
  }, {
    ownKeys: () => Array.from(values.keys()),
    getOwnPropertyDescriptor: (_target, key) => typeof key === 'string' && values.has(key) ? { configurable: true, enumerable: true, value: values.get(key) } : undefined,
  })
}

const jsonResponse = (payload: unknown): Response =>
  ({
    ok: true,
    status: 200,
    json: async () => payload,
    text: async () => JSON.stringify(payload),
  }) as Response

const northRing = [
  [-93.72, 42.02],
  [-93.71, 42.02],
  [-93.71, 42.03],
  [-93.72, 42.03],
  [-93.72, 42.02],
]

const southRing = [
  [-93.68, 42.08],
  [-93.66, 42.08],
  [-93.66, 42.1],
  [-93.68, 42.1],
  [-93.68, 42.08],
]

const bootConfig = {
  modes: ['baseline', 'agronomic_rag', 'mock'],
  models: ['mock'],
  model_profiles: [{ id: 'mock', role: 'test', max_tokens: 120 }],
  rag_configs: ['configs/rag_governed_runtime_v2.yaml'],
  default_rag_config: 'configs/rag_governed_runtime_v2.yaml',
  network: { mode: 'online', external_calls_allowed: true, telemetry_enabled: false },
}

const adapterReadiness = {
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
  boundary: 'Test adapter readiness.',
}

const emptyDemoFields = {
  schema_version: 'open_agronomy_agent.demo_fields.v1',
  storage: {
    mode: 'account_workspace',
    workspace_id: 'workspace-demo',
    workspace_name: 'My agronomy workspace',
    boundary: 'Stored fields are local workspace records.',
  },
  fields: [],
}

const uploadPayload = {
  schema_version: 'open_agronomy_agent.boundary_upload.v1',
  filename: 'two-fields.geojson',
  content_type: 'application/geo+json',
  source_format: 'geojson',
  import_receipt: { schema_version: 'open_agronomy_agent.vector_import.v1', source_sha256: 'a'.repeat(64), source_bytes: 1234 },
  coordinate_reference: {
    target_crs: 'EPSG:4326', label: 'WGS84 longitude/latitude', reprojected: false,
    sources: [{ layer: 'geojson', source_crs: 'EPSG:4326', crs_basis: 'RFC7946', target_crs: 'EPSG:4326', reprojected: false }],
  },
  feature_count: 2,
  parsed_feature_count: 2,
  selected_feature_id: 'geojson:0',
  geometry: { type: 'Polygon', coordinates: [northRing] },
  geometry_type: 'Polygon',
  bbox: [-93.72, 42.02, -93.71, 42.03],
  acres: 25,
  feature_collection: {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        id: 'geojson:0',
        properties: { name: 'North field' },
        geometry: { type: 'Polygon', coordinates: [northRing] },
      },
      {
        type: 'Feature',
        id: 'geojson:1',
        properties: { name: 'South field' },
        geometry: { type: 'Polygon', coordinates: [southRing] },
      },
    ],
  },
  feature_summaries: [
    {
      id: 'geojson:0',
      label: 'North field',
      geometry_type: 'Polygon',
      bbox: [-93.72, 42.02, -93.71, 42.03],
      acres: 25,
      selected: true,
      properties: { name: 'North field', upload_source_layer: 'geojson', upload_source_feature_index: 0, upload_source_feature_id: 'native-north', year_list: [1980, 2022], current_crop: null },
    },
    {
      id: 'geojson:1',
      label: 'South field',
      geometry_type: 'Polygon',
      bbox: [-93.68, 42.08, -93.66, 42.1],
      acres: 100,
      selected: false,
      properties: { name: 'South field', upload_source_layer: 'geojson', upload_source_feature_index: 1, upload_source_feature_id: 'native-south', year_list: [2022], current_crop: null },
    },
  ],
  regional_intersections: [
    {
      layer_id: 'nrcs_mlra',
      layer_label: 'USDA NRCS Major Land Resource Areas',
      system: 'NRCS MLRA',
      code: 'MLRA_103',
      name: 'Central Iowa and Minnesota Till Prairies',
      label: 'Central Iowa and Minnesota Till Prairies',
      source_url: 'https://www.nrcs.usda.gov/resources/data-and-reports/major-land-resource-area-mlra',
      confidence: 0.94,
      coverage_estimate: 1,
      match_reason: 'Official ArcGIS FeatureServer spatial intersection',
      source: 'official_arcgis_feature_service',
    },
  ],
  regional_feature_collection: { type: 'FeatureCollection', features: [] },
  geo_errors: [],
  official_layer_status: [
    {
      layer_id: 'nrcs_mlra',
      label: 'USDA NRCS Major Land Resource Areas',
      system: 'NRCS MLRA',
      status: 'matched',
      match_count: 1,
      message: 'matched official polygon',
    },
  ],
  warnings: ['2 upload features were detected; the largest polygon or first point was selected by default.'],
  status_message: 'two-fields.geojson loaded with 2 features.',
  boundary: 'Uploaded boundaries are field context, not legal boundary evidence.',
}

const uploadLayerErrorPayload = {
  ...uploadPayload,
  regional_intersections: [],
  regional_feature_collection: { type: 'FeatureCollection', features: [] },
  geo_errors: [{ layer_id: 'nrcs_mlra', message: 'NRCS MLRA FeatureServer timeout' }],
  official_layer_status: [
    {
      layer_id: 'nrcs_mlra',
      label: 'USDA NRCS Major Land Resource Areas',
      system: 'NRCS MLRA',
      status: 'error',
      match_count: 0,
      message: 'NRCS MLRA FeatureServer timeout',
      source_url: 'https://www.nrcs.usda.gov/resources/data-and-reports/major-land-resource-area-mlra',
    },
  ],
  status_message: 'two-fields.geojson loaded; official regional layer intersection needs attention.',
}

const southPriors = {
  location_text: 'Iowa Des Moines Lobe corn soil phosphorus boundary 4 vertices 50 acres',
  candidate_regions: [
    {
      label: 'Southern Iowa Drift Plain',
      name: 'Southern Iowa Drift Plain',
      layer: 'epa_l3_us',
      system: 'EPA Level III Ecoregion',
      code: '47',
      confidence: 0.92,
    },
  ],
  boosted_namespaces: ['regional_environment_context'],
  evidence: ['official_polygon_intersection'],
  missing_context: [],
  uncertainty: 'low',
  used_as_prior_only: true,
  not_field_specific_fact: true,
  disclaimer: 'Official regional polygons are context priors.',
  ui_notice: 'Official regional polygons intersected the uploaded or drawn field geometry.',
  recommended_followups: ['Confirm the field boundary.'],
  regional_intersections: [
    {
      layer_id: 'epa_l3_us',
      layer_label: 'EPA Level III Ecoregions of the Continental United States',
      system: 'EPA Level III Ecoregion',
      code: '47',
      name: 'Southern Iowa Drift Plain',
      label: 'Southern Iowa Drift Plain',
      source_url: 'https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states',
      confidence: 0.92,
      coverage_estimate: 1,
      match_reason: 'Official ArcGIS FeatureServer spatial intersection',
      source: 'official_arcgis_feature_service',
    },
  ],
  regional_feature_collection: { type: 'FeatureCollection', features: [] },
  geo_errors: [],
  official_layer_status: [
    {
      layer_id: 'epa_l3_us',
      label: 'EPA Level III Ecoregions of the Continental United States',
      system: 'EPA Level III Ecoregion',
      status: 'matched',
      match_count: 1,
      message: 'matched official polygon',
    },
  ],
}

const pointPriors = {
  location_text: 'Iowa Des Moines Lobe corn soil phosphorus point',
  candidate_regions: [
    {
      label: 'Central Iowa and Minnesota Till Prairies',
      name: 'Central Iowa and Minnesota Till Prairies',
      layer: 'nrcs_mlra',
      system: 'NRCS MLRA',
      code: 'MLRA_103',
      confidence: 0.94,
    },
  ],
  boosted_namespaces: ['regional_environment_context', 'soil_water'],
  evidence: ['official_polygon_intersection'],
  missing_context: [],
  uncertainty: 'low',
  used_as_prior_only: true,
  not_field_specific_fact: true,
  disclaimer: 'Official regional polygons are context priors.',
  ui_notice: 'Official regional polygons intersected the uploaded or drawn field geometry.',
  recommended_followups: ['Confirm the point is inside the field before acting.'],
  regional_intersections: [
    {
      layer_id: 'nrcs_mlra',
      layer_label: 'USDA NRCS Major Land Resource Areas',
      system: 'NRCS MLRA',
      code: 'MLRA_103',
      name: 'Central Iowa and Minnesota Till Prairies',
      label: 'Central Iowa and Minnesota Till Prairies',
      source_url: 'https://www.nrcs.usda.gov/resources/data-and-reports/major-land-resource-area-mlra',
      confidence: 0.94,
      coverage_estimate: 1,
      match_reason: 'Official ArcGIS FeatureServer spatial intersection',
      source: 'official_arcgis_feature_service',
    },
  ],
  regional_feature_collection: { type: 'FeatureCollection', features: [] },
  geo_errors: [],
  official_layer_status: [
    {
      layer_id: 'nrcs_mlra',
      label: 'USDA NRCS Major Land Resource Areas',
      system: 'NRCS MLRA',
      status: 'matched',
      match_count: 1,
      message: 'matched official polygon',
    },
  ],
}

const abPriors = {
  boosted_namespaces: ['regional_environment_context', 'soil_water', 'crop_management'],
  evidence: ['official_polygon_intersection'],
  missing_context: [],
  uncertainty: 'low',
  used_as_prior_only: true,
  not_field_specific_fact: true,
  disclaimer: 'Mapped soils are regional context.',
  ui_notice: 'Official regional polygons intersected the sample field geometry.',
  recommended_followups: ['Confirm current soil, drainage, field history, and crop goals.'],
  regional_feature_collection: { type: 'FeatureCollection', features: [] },
  geo_errors: [],
  location_text: 'Alberta Leduc County barley boundary 4 vertices 160 acres',
  candidate_regions: [{
    label: 'Alberta detailed soil map unit MMNV9/U1l',
    name: 'Alberta detailed soil map unit MMNV9/U1l',
    layer: 'ab_detailed_soil',
    system: 'AAFC Alberta Detailed Soil Survey',
    code: 'AB_SOIL_ABD192014361',
    confidence: 1,
  }],
  regional_intersections: [{
    layer_id: 'ab_detailed_soil',
    layer_label: 'AAFC Alberta Detailed Soil Survey',
    system: 'AAFC Alberta Detailed Soil Survey',
    code: 'AB_SOIL_ABD192014361',
    name: 'Alberta detailed soil map unit MMNV9/U1l',
    label: 'Alberta detailed soil map unit MMNV9/U1l',
    confidence: 1,
    coverage_estimate: 1,
    match_reason: 'Bundled official geospatial layer intersection',
    source: 'bundled_official_geospatial_layer',
    soil_summary: '35% Malmo; 35% Navarre; 15% Ponoka',
    drainage_class: 'well to imperfectly drained',
    slope_class: '1%',
  }],
  official_layer_status: [{
    layer_id: 'ab_detailed_soil',
    label: 'AAFC Alberta Detailed Soil Survey',
    system: 'AAFC Alberta Detailed Soil Survey',
    status: 'matched',
    match_count: 1,
    message: 'matched bundled official polygon',
  }],
}

const skPriors = {
  location_text: 'Saskatchewan Regina Plain spring wheat boundary 4 vertices 96 acres',
  candidate_regions: [
    {
      label: 'Saskatchewan detailed soil map unit SK-40147',
      name: 'Saskatchewan detailed soil map unit SK-40147',
      layer: 'sk_detailed_soil',
      system: 'AAFC Saskatchewan Detailed Soil Survey',
      code: 'SK_SOIL_40147',
      confidence: 0.94,
    },
  ],
  boosted_namespaces: ['regional_environment_context', 'soil_water', 'crop_management'],
  evidence: ['official_polygon_intersection'],
  missing_context: [],
  uncertainty: 'low',
  used_as_prior_only: true,
  not_field_specific_fact: true,
  disclaimer: 'Detailed soil polygons are context priors, not current field truth.',
  ui_notice: 'The bundled Saskatchewan detailed soil polygon intersected the sample field geometry.',
  recommended_followups: ['Confirm field variability, soil profile, nutrient status, salinity, and drainage performance.'],
  regional_intersections: [
    {
      layer_id: 'sk_detailed_soil',
      layer_label: 'Saskatchewan Detailed Soil Survey',
      system: 'AAFC Saskatchewan Detailed Soil Survey',
      code: 'SK_SOIL_40147',
      name: 'Saskatchewan detailed soil map unit SK-40147',
      label: 'Saskatchewan detailed soil map unit SK-40147',
      source_url: 'https://open.canada.ca/data/en/dataset/3734623c-25c5-4e69-936d-26f764a2807f',
      confidence: 0.94,
      coverage_estimate: 1,
      match_reason: 'Installed OGL-Canada Saskatchewan DSS v3 intersection',
      source: 'bundled_official_geospatial_layer',
      source_scale_label: '1:100,000',
      drainage_class: 'Well',
      capability_class: '2',
      erosion_risk: 'Very Low',
      slope_class: '0 - 2%',
      surface_texture_group: 'Fine',
      boundary: 'Generalized regional context, not current field truth.',
    },
  ],
  regional_feature_collection: { type: 'FeatureCollection', features: [] },
  geo_errors: [],
  official_layer_status: [
    {
      layer_id: 'sk_detailed_soil',
      label: 'Saskatchewan Detailed Soil Survey',
      system: 'AAFC Saskatchewan Detailed Soil Survey',
      status: 'matched',
      match_count: 1,
      message: 'matched bundled official polygon',
    },
  ],
}

const mbPriors = {
  ...abPriors,
  location_text: 'Manitoba Aspen Parkland canola boundary 4 vertices 320 acres',
  candidate_regions: [{
    label: 'Manitoba detailed soil map unit MB-802',
    name: 'Manitoba detailed soil map unit MB-802',
    layer: 'mb_detailed_soil',
    system: 'AAFC Manitoba Detailed Soil Survey',
    code: 'MB_SOIL_802',
    confidence: 0.94,
  }],
  regional_intersections: [{
    ...abPriors.regional_intersections[0],
    layer_id: 'mb_detailed_soil',
    layer_label: 'Manitoba Detailed Soil Survey',
    system: 'AAFC Manitoba Detailed Soil Survey',
    code: 'MB_SOIL_802',
    name: 'Manitoba detailed soil map unit MB-802',
    label: 'Manitoba detailed soil map unit MB-802',
    source_scale_range: '1:20,000 to 1:126,720',
  }],
  official_layer_status: [{
    ...abPriors.official_layer_status[0],
    layer_id: 'mb_detailed_soil',
    label: 'Manitoba Detailed Soil Survey',
    system: 'AAFC Manitoba Detailed Soil Survey',
  }],
}

const nasdiConditions = {
  tool: 'aafc_nasdi_agroclimate',
  status: 'available',
  source: 'https://open.canada.ca/data/en/dataset/2b72996a-2905-4cea-a565-8bfb85cd42ac',
  source_name: 'AAFC National Agroclimate Data Service',
  observation_end: '2026-07-12',
  data_age_days: 7,
  freshness_status: 'current',
  sample_point_count: 3,
  indicator_summary: {
    spi: { label: 'Standardized Precipitation Index', units: 'standardized anomaly', time_window: '013w', value: 0.43 },
    spei: { label: 'Standardized Precipitation Evapotranspiration Index', units: 'standardized anomaly', time_window: '013w', value: 0.79 },
    temperature_anomaly: { label: 'Difference from normal temperature', units: 'degrees C', time_window: '004w', value: 2.02 },
    percent_of_average_precipitation: { label: 'Percent of average precipitation', units: 'percent', time_window: '013w', value: 103.875 },
  },
  boundary: 'Regional grid context, not a field measurement or prescription.',
}

const nasaPowerConditions = {
  tool: 'nasa_power_daily',
  source: 'https://power.larc.nasa.gov/api/temporal/daily/point?example=true',
  cache_hit: true,
  latitude: 53.25,
  longitude: -113.6,
  start: '20260809',
  end: '20260811',
  parameter_summary: {
    T2M: { days: 3, mean: 19.25, sum: 57.75 },
    PRECTOTCORR: { days: 3, mean: 1.075, sum: 3.225 },
    WS2M: { days: 3, mean: 2.875, sum: 8.625 },
  },
  boundary: 'NASA POWER is gridded weather context, not an on-field sensor.',
}

const privateKnowledgeInspection = {
  schema_version: 'open_agronomy_agent.ephemeral_private_knowledge.v1',
  filename: 'manitoba-note.txt',
  content_type: 'text/plain',
  raw_sha256: 'a'.repeat(64),
  parse_status: 'ready',
  persisted: false,
  training_eligible: false,
  retrieval_policy: 'context_only',
  quality_flags: [],
  chunks: [
    {
      doc_id: 'private-aaaaaaaaaaaaaaaa-001',
      title: 'manitoba-note.txt · local private excerpt 1',
      text: 'Inspect five sites and keep the pesticide decision tied to the current label.',
      source: 'private-upload:manitoba-note.txt',
      source_id: 'private-aaaaaaaaaaaaaaaa',
      source_type: 'user_upload_private',
      score: 0,
      tags: ['private local reference'],
      jurisdictions: [],
      languages: [],
      retrieval_policy: 'context_only',
      content_risk_tags: ['workspace_source_unverified_for_decisive_use'],
      license_status: 'user_supplied_private_unverified',
      raw_sha256: 'a'.repeat(64),
      chunk_sha256: 'b'.repeat(64),
      visibility: 'ephemeral_browser_session',
      chunk_index: 0,
      training_eligible: false,
      retrieval_method: 'browser_query_lexical_rank_v1',
    },
  ],
  boundary: 'Parsed locally and not retained.',
}

const installFetchMock = (
  demoFields: { schema_version: string; storage: typeof emptyDemoFields.storage; fields: Array<Record<string, unknown>> } = emptyDemoFields,
  boundaryUpload: Record<string, unknown> = uploadPayload,
  initialSessions: Array<Record<string, unknown>> = [],
) => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/sessions?include_archived=true&include_turns=false') return jsonResponse(initialSessions)
    if (url === '/api/configs') return jsonResponse(bootConfig)
    if (url === '/api/tools/public-adapter-readiness') return jsonResponse(adapterReadiness)
    if (url === '/api/fields' && (!init?.method || init.method === 'GET')) return jsonResponse(demoFields)
    if (url === '/api/fields' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body || '{}'))
      return jsonResponse({
        schema_version: 'open_agronomy_agent.demo_field_saved.v1',
        storage: emptyDemoFields.storage,
        field: {
          id: 'field-context-1',
          field_context_id: 'field-context-1',
          name: body.name,
          crop: body.field.crop,
          region: body.field.region,
          jurisdiction: body.field.jurisdiction,
          acres: body.field.acres,
          concern: body.field.concern,
          notes: body.field.notes,
          geometry: body.geometry,
          regionalContext: body.regionalContext,
          geoPriors: body.geoPriors,
          sourceBoundary: body.sourceBoundary,
          createdAt: '2026-07-10T18:00:00Z',
          storageMode: 'account_workspace',
        },
      })
    }
    if (url.startsWith('/api/fields/') && init?.method === 'PATCH') {
      const body = JSON.parse(String(init.body || '{}'))
      const fieldContextId = url.split('/').pop() || 'field-context-1'
      return jsonResponse({
        schema_version: 'open_agronomy_agent.demo_field_updated.v1',
        storage: emptyDemoFields.storage,
        field: {
          id: fieldContextId,
          field_context_id: fieldContextId,
          name: body.name,
          crop: body.field.crop,
          region: body.field.region,
          jurisdiction: body.field.jurisdiction,
          acres: body.field.acres,
          concern: body.field.concern,
          notes: body.field.notes,
          geometry: body.geometry,
          regionalContext: body.regionalContext,
          geoPriors: body.geoPriors,
          sourceBoundary: body.sourceBoundary,
          createdAt: '2026-07-10T18:00:00Z',
          updatedAt: '2026-08-12T18:00:00Z',
          storageMode: 'account_workspace',
        },
      })
    }
    if (
      url.endsWith('/context-packs/quebec-lidar/plan')
      && init?.method === 'POST'
    ) {
      return jsonResponse({
        schema_version: 'open_agronomy_agent.demo_quebec_lidar_pack_plan.v1',
        status: 'ready_to_download',
        field_context_id: 'field-quebec',
        plan_sha256: 'a'.repeat(64),
        receipt: {
          matched_tile_count: 1,
          field_geometry_sha256: 'd'.repeat(64),
          exact_geometry_included: false,
          tile_identifiers_included: false,
          download_urls_included: false,
          retrieval_policy: 'context_only',
          query_ready: false,
          boundary: 'Availability only.',
        },
        preparation: {
          planning_network_request_attempted: false,
          private_plan_retained_by_server: false,
          automatic_download_started: false,
          download_requires_explicit_operator_network_permission: true,
          operator_workflow: 'docs/quebec_lidar_offline_pack_workflow_20260725.md',
        },
        boundary: 'This local check reports source availability only.',
      })
    }
    if (url.startsWith('/api/geo/boundary-upload?')) return jsonResponse(boundaryUpload)
    if (url === '/api/private-knowledge/inspect') return jsonResponse(privateKnowledgeInspection)
    if (url === '/api/tools/weather-power') return jsonResponse(nasaPowerConditions)
    if (url === '/api/geo/priors') {
      const body = JSON.parse(String(init?.body || '{}'))
      if (body.geometry?.type === 'Point') return jsonResponse(pointPriors)
      const firstLongitude = body.geometry?.coordinates?.[0]?.[0]?.[0]
      if (firstLongitude < -110) return jsonResponse(abPriors)
      if (firstLongitude < -100) return jsonResponse(skPriors)
      if (firstLongitude < -95) return jsonResponse(mbPriors)
      return jsonResponse(southPriors)
    }
    if (url === '/api/tools/aafc-nasdi-agroclimate') return jsonResponse(nasdiConditions)
    if (url === '/api/geo/packs') {
      return jsonResponse({
        schema_version: 'open_agronomy_agent.spatial_packs_catalog.v1',
        network_mode: 'online',
        install_allowed: true,
        storage_location: '/var/lib/open-agronomy/spatial-packs',
        packs: [
          {
            profile_id: 'prairie-dss-v1',
            label: 'Prairie Detailed Soil Survey',
            description: 'Offline AB, SK, and MB Detailed Soil Survey layers.',
            layers: [
              { id: 'ab_detailed_soil', label: 'Alberta Detailed Soil Survey', source_id: 'ab-dss', status: 'not_installed' },
            ],
            required_disk_mb: 1536,
            estimated_download_mb: 320,
            estimated_installed_mb: 980,
            status: 'not_installed',
            installed_path: null,
            verified_at: null,
            managed: true,
            errors: [],
            job: null,
          },
        ],
      })
    }
    return jsonResponse({})
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const installDegradedFetchMock = () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/sessions?include_archived=true&include_turns=false') return jsonResponse([])
    if (url === '/api/configs') return jsonResponse(bootConfig)
    if (url === '/api/tools/public-adapter-readiness') throw new Error('adapter readiness unavailable')
    if (url === '/api/fields' && (!init?.method || init.method === 'GET')) throw new Error('field storage unavailable')
    if (url.startsWith('/api/geo/boundary-upload?')) return jsonResponse(uploadLayerErrorPayload)
    return jsonResponse({})
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const installConversationFetchMock = () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url === '/api/sessions?include_archived=true&include_turns=false') {
      return jsonResponse([
        {
          session_id: 'session-conversation',
          name: 'Conference field review',
          context: { field_conversation_key: 'sample:central-alberta-barley' },
          turns: [
            {
              turn_id: 'turn-conversation',
              user_message: 'Should I add nitrogen after this wet spring?',
              answer: 'Check crop stage, application history, drainage, and current crop condition before changing the rate.',
              answer_status: 'draft',
              trace: {
                route: { question_type: 'fertility_diagnostic', risk_level: 'medium' },
                retrieved_docs: Array.from({ length: 6 }, (_, index) => ({
                  rank: index + 1,
                  doc_id: `doc-${index + 1}`,
                  title: `Agronomy source ${index + 1}`,
                  source_type: 'applied_guidance',
                  score: 1 - index * 0.05,
                })),
                graph_hits: [{
                  rank: 1,
                  node_id: 'soil-water-node',
                  name: 'Soil water status',
                  kind: 'concept',
                  neighbors: [],
                  evidence: 'Soil water status changes nutrient availability and field trafficability.',
                }],
                tool_invocations: [],
              },
            },
          ],
        },
      ])
    }
    if (url === '/api/configs') return jsonResponse(bootConfig)
    if (url === '/api/tools/public-adapter-readiness') return jsonResponse(adapterReadiness)
    if (url === '/api/fields') return jsonResponse(emptyDemoFields)
    return jsonResponse({})
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

beforeEach(() => {
  window.location.hash = '#analyze'
  Object.defineProperty(window, 'localStorage', {
    value: createTestStorage(),
    configurable: true,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  window.location.hash = ''
})

const openPrimaryPage = (name: 'Map' | 'Fields') => {
  act(() => { window.location.hash = name === 'Map' ? '#analyze' : '#farms'; window.dispatchEvent(new HashChangeEvent('hashchange')) })
  if (name === 'Map') fireEvent.click(screen.getByRole('button', { name: 'Map' }))
}

const selectActiveField = async (value: string) => {
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Active field' })).toBeEnabled())
  fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value } })
}

const selectExample = async (id = 'central-alberta-barley', returnToMap = false) => {
  await screen.findByText('Connected')
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Active field' })).toBeEnabled())
  fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: `sample:${id}` } })
  if (returnToMap) openPrimaryPage('Map')
}

const requestMapWeather = () => {
  fireEvent.click(screen.getByLabelText('NASA POWER field weather'))
  fireEvent.click(screen.getByRole('button', { name: 'Refresh NASA POWER field weather' }))
}

describe('Open Agronomy map upload workflow', () => {
  it('opens conversation and the real map together on a fresh desktop session without remounting the map on view toggles', async () => {
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })))
    installFetchMock()
    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    expect(screen.getByRole('button', { name: 'Together' })).toHaveAttribute('aria-pressed', 'true')
    const initialMap = await screen.findByTestId('mock-leaflet-map')
    expect(initialMap).toHaveAttribute('data-geometry-kind', 'none')
    expect(screen.getByLabelText('Your question')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Conversation' }))
    expect(screen.getByTestId('mock-leaflet-map')).toBe(initialMap)
    expect(screen.getByTestId('mock-leaflet-map')).not.toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Map' }))
    expect(screen.getByTestId('mock-leaflet-map')).toBe(initialMap)
    expect(screen.getByTestId('mock-leaflet-map')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Together' }))
    expect(screen.getByTestId('mock-leaflet-map')).toBe(initialMap)
    expect(screen.getByTestId('mock-leaflet-map')).toBeVisible()
  })

  it('starts with conversation and lets users inspect runtime or map without losing a drafted question', async () => {
    installFetchMock()
    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    expect(screen.getByRole('button', { name: 'Conversation' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('No field attached')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Convert units' }))
    const question = screen.getByLabelText('Your question')
    expect(question).toHaveValue('Convert 100 lb/ac to kg/ha.')
    expect(question).toHaveFocus()
    expect(screen.getByText('No answer request yet.')).not.toBeVisible()
    fireEvent.click(screen.getByText('Runtime & request details'))
    expect(screen.getByText('No answer request yet.')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Map' }))
    fireEvent.click(screen.getByRole('button', { name: 'Conversation' }))
    expect(question).toHaveValue('Convert 100 lb/ac to kg/ha.')
    expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled()
  })

  it('updates the next-question context when an example is selected and keeps its provenance explicit', async () => {
    installFetchMock()
    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    fireEvent.click(screen.getByRole('button', { name: /Explore an example field/i }))
    const context = screen.getByLabelText('Context for next question')
    expect(within(context).getByText('Demonstration inputs')).toBeVisible()
    expect(within(context).getByText(/barley · Boundary · area estimate/i)).toBeVisible()
    fireEvent.click(within(context).getByText('Demonstration inputs'))
    expect(within(context).getByText(/Example field for demonstration/)).toBeVisible()
    fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: '' } })
    expect(screen.getByText('No field attached')).toBeVisible()
    expect(screen.queryByText('Demonstration inputs')).not.toBeInTheDocument()
  })

  it('keeps primary and review navigation open with information pages in the footer', async () => {
    installFetchMock()
    render(<OpenAgronomyApp />)

    const navigation = screen.getByRole('navigation', { name: 'Primary' })
    const primaryButtons = Array.from(navigation.querySelectorAll(':scope > button'))
    expect(primaryButtons.map(button => button.textContent)).toEqual(['Farms', 'Records', 'Questions'])
    expect(within(navigation).getByRole('button', { name: 'Questions' })).toHaveAttribute('aria-current', 'page')
    const review = screen.getByRole('navigation', { name: 'Review' })
    const reviewButtons = within(review).getAllByRole('button')
    expect(reviewButtons.map(button => button.textContent)).toEqual(['Data management'])
    expect(within(review).queryByRole('button', { name: 'Evidence' })).not.toBeInTheDocument()
    const information = screen.getByRole('navigation', { name: 'Information' })
    expect(within(information).getByRole('button', { name: 'Privacy' })).toBeVisible()
    expect(within(information).getByRole('button', { name: 'About' })).toBeVisible()
    fireEvent.click(within(review).getByRole('button', { name: 'Data management' }))
    expect(await screen.findByRole('heading', { name: 'Data management' })).toBeInTheDocument()
    expect(within(review).getByRole('button', { name: 'Data management' })).toHaveAttribute('aria-current', 'page')
  })

  it('redirects legacy #evidence links into Questions and omits temporary-point actions', async () => {
    window.location.hash = '#evidence'
    installFetchMock()
    render(<OpenAgronomyApp />)

    expect(await screen.findByRole('heading', { name: 'Questions' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Questions' })).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByRole('button', { name: 'Use a temporary point' })).not.toBeInTheDocument()
  })

  it('opens Data management directly on the Map data packs tab from #sources?tab=packs and map shortcut', async () => {
    window.location.hash = '#analyze'
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)

    fireEvent.click(await screen.findByRole('button', { name: 'Map' }))
    const managePacks = await screen.findByRole('button', { name: 'Mock manage data packs' })
    fireEvent.click(managePacks)

    expect(await screen.findByRole('heading', { name: 'Data management' })).toBeVisible()
    expect(window.location.hash).toBe('#sources?tab=packs')
    expect(await screen.findByRole('button', { name: 'Map data packs' })).toHaveAttribute('aria-pressed', 'true')
    const packsRegion = await screen.findByRole('region', { name: 'Offline map data packs' })
    expect(packsRegion).toBeVisible()
    expect(await within(packsRegion).findByText('Prairie Detailed Soil Survey')).toBeVisible()
    expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/geo/packs')).toBe(true)
  })

  it('opens Farms from an old Benchmarks bookmark without requesting benchmark data', async () => {
    window.location.hash = '#benchmarks'
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)

    expect(await screen.findByRole('heading', { name: 'Farms' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Farms' })).toHaveAttribute('aria-current', 'page')
    expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith('/api/benchmarks/'))).toBe(false)
  })

  it('keeps the general question blank until the Alberta example is explicitly selected', async () => {
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)

    expect(await screen.findByRole('button', { name: /Explore an example field/i })).toBeInTheDocument()
    openPrimaryPage('Map')
    expect(screen.getByRole('combobox', { name: 'Active field' })).toHaveValue('')
    expect(await screen.findByTestId('mock-leaflet-map')).toHaveAttribute('data-geometry-kind', 'none')
    expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/geo/priors')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: /Explore an example field/i }))
    expect(await screen.findByText(/Regional context refreshed: AAFC Alberta Detailed Soil Survey AB_SOIL_ABD192014361/i)).toBeInTheDocument()
    expect(await screen.findByTestId('mock-leaflet-map')).toHaveAttribute('data-geometry-kind', 'polygon')
    expect(screen.getByTestId('mock-leaflet-map')).toHaveAttribute('data-first-lon', '-113.608')


    const priorsCall = fetchMock.mock.calls.find(([url, init]) => {
      if (String(url) !== '/api/geo/priors' || init?.method !== 'POST') return false
      const body = JSON.parse(String(init.body || '{}'))
      return body.geometry?.coordinates?.[0]?.[0]?.[0] === -113.608
    })
    expect(priorsCall).toBeTruthy()
  })

  it('runs field insights only on demand and keeps unsaved drawing edits out of analysis', async () => {
    const fetchMock = installFetchMock()
    const base = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => String(input) === '/api/geo/field-analysis'
      ? jsonResponse({ schema_version: 'open_agronomy_agent.field_map_analysis.v1', status: 'complete',
          geometry: { type: 'Polygon', status: 'complete', area_ha: 95, area_ac: 234.7, perimeter_m: 3910,
            location: { latitude: 53.3, longitude: -113.6 }, method: 'WGS84 ellipsoid' }, layers: [], warnings: [], elapsed_ms: 1 })
      : base(input, init))
    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    await waitFor(() => expect(screen.getByLabelText('Active field')).toBeEnabled())
    fireEvent.change(screen.getByLabelText('Active field'), { target: { value: 'sample:central-alberta-barley' } })
    openPrimaryPage('Map')
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/geo/field-analysis')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Field insights' }))
    expect(await screen.findByText('95 ha')).toBeVisible()
    const analysisCall = fetchMock.mock.calls.find(([url]) => String(url) === '/api/geo/field-analysis')!
    const body = JSON.parse(String(analysisCall[1]?.body))
    expect(body.geometry.type).toBe('Polygon')
    expect(body.geometry.coordinates[0][0]).toEqual([-113.608, 53.296])
    expect(body).not.toHaveProperty('acres')
    fireEvent.click(screen.getByRole('button', { name: 'Close Field insights' }))
    expect((analysisCall[1]?.signal as AbortSignal).aborted).toBe(true)
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/geo/field-analysis')).toHaveLength(1)
  })

  it('labels an online partial weather window with observed dates rather than requested dates', async () => {
    const base = installFetchMock()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => String(input) === '/api/tools/weather-power'
      ? Promise.resolve(jsonResponse({ ...nasaPowerConditions, cache_hit: false, status: 'partial_available', requested_day_count: 3, observed_day_count: 1,
          observation_start: '2026-09-25', observation_end: '2026-09-25', parameter_summary: {
            T2M: { days: 1, mean: 12.5 }, PRECTOTCORR: { days: 1, sum: 0 }, WS2M: { days: 1, mean: 2.4 },
          } })) : base(input, init)))
    render(<OpenAgronomyApp />)
    await selectExample('central-alberta-barley', true)
    requestMapWeather()
    expect(await screen.findByTestId('map-nasa-power-summary')).toHaveTextContent('1/3 days')
    expect(screen.getByText('1 of 3 requested days available')).toBeVisible()
    expect(screen.getByText('Observed Sep 25, 2026')).toBeVisible()
    expect(screen.getByText('0.0 mm')).toBeVisible()
    expect(screen.getByText(/published gridded observations only/)).toBeVisible()
  })

  it('does not present an empty successful weather response as available observations', async () => {
    const base = installFetchMock()
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => String(input) === '/api/tools/weather-power'
      ? Promise.resolve(jsonResponse({ ...nasaPowerConditions, status: 'no_data', requested_day_count: 3, observed_day_count: 0, parameter_summary: {} })) : base(input, init)))
    render(<OpenAgronomyApp />)
    await selectExample('central-alberta-barley', true)
    requestMapWeather()
    await screen.findByText('unavailable', { selector: '.map-weather-pill small' })
    expect(screen.queryByTestId('map-nasa-power-summary')).not.toBeInTheDocument()
    expect(screen.getByText('No usable observations in this window')).toBeVisible()
    expect(screen.getByText(/No usable weather observations have been published/)).toBeVisible()
  })

  it('shows recent NASA POWER field weather on the Questions map and refreshes it on demand', async () => {
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)

    await selectExample('central-alberta-barley', true)

    expect(screen.getByText('Check weather', { selector: '.map-weather-pill small' })).toBeVisible()
    expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/tools/weather-power')).toBe(false)
    requestMapWeather()
    expect(await screen.findByTestId('map-nasa-power-summary')).toHaveTextContent('3.2 mm · 2.9 m/s')
    expect(screen.getByText('Recent gridded weather')).toBeInTheDocument()
    expect(screen.getByText('19.3 °C')).toBeInTheDocument()
    expect(screen.getByText('3.2 mm')).toBeInTheDocument()
    expect(screen.getByText('2.9 m/s')).toBeInTheDocument()
    expect(screen.getByText(/Gridded satellite weather/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Official NASA POWER response' })).toHaveAttribute('href', nasaPowerConditions.source)

    fireEvent.click(screen.getByRole('button', { name: 'Refresh NASA POWER field weather' }))
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.filter(([url]) => String(url) === '/api/tools/weather-power'),
      ).toHaveLength(2)
    })
    const weatherCall = fetchMock.mock.calls.find(([url]) => String(url) === '/api/tools/weather-power')
    const weatherBody = JSON.parse(String(weatherCall?.[1]?.body || '{}'))
    expect(weatherBody).toMatchObject({
      parameters: ['T2M', 'PRECTOTCORR', 'WS2M'],
    })
    expect(weatherBody.lat).toBeCloseTo(53.3, 6)
    expect(weatherBody.lon).toBeCloseTo(-113.6, 6)
  })

  it('restores the selected account field after reload so new turns retain field lineage', async () => {
    const storedField = {
      id: 'field-restored',
      field_context_id: 'field-restored',
      name: 'Restored Fraser Valley field',
      crop: 'mixed cropping',
      region: 'Fraser Valley',
      jurisdiction: 'British Columbia',
      acres: '96',
      concern: 'standing water in the northeast corner',
      notes: '',
      geometry: {
        kind: 'polygon',
        points: [
          { lat: 49.04, lon: -122.31 },
          { lat: 49.04, lon: -122.29 },
          { lat: 49.06, lon: -122.29 },
          { lat: 49.06, lon: -122.31 },
        ],
        acres: 96,
      },
      regionalContext: 'AAFC Canada Ecozone 13',
      geoPriors: abPriors,
      sourceBoundary: 'Regional context is not field truth.',
      createdAt: '2026-07-25T12:00:00Z',
      updatedAt: '2026-07-26T12:00:00Z',
      storageMode: 'account_workspace',
    }
    window.localStorage.setItem('open-agronomy-agent.active-field.v1', 'field-restored')
    const fetchMock = installFetchMock(
      { ...emptyDemoFields, fields: [storedField] },
      uploadPayload,
      [{
        session_id: 'session-restored',
        context: {
          field_context_id: 'field-restored',
          field_conversation_key: 'field:field-restored',
        },
        turns: [],
      }],
    )

    render(<OpenAgronomyApp />)
    expect(await screen.findByRole('heading', { name: 'Questions · Restored Fraser Valley field' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Active field' })).toHaveValue('field-restored')
    expect(window.localStorage.getItem('open-agronomy-agent.active-field.v1')).toBe('field-restored')
  })

  it('creates a blank field through the guided boundary workflow before storing it', async () => {
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)

    const addField = screen.getByRole('button', { name: 'Add field' })
    await waitFor(() => expect(addField).toBeEnabled())
    fireEvent.click(addField)
    const setup = await screen.findByRole('dialog', { name: 'Add a field' })
    fireEvent.change(within(setup).getByLabelText('Field name'), { target: { value: 'West quarter' } })
    fireEvent.change(within(setup).getByLabelText(/Crop/), { target: { value: 'oats' } })
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    expect(within(setup).getByText('Step 2 of 3')).toBeInTheDocument()
    fireEvent.click(within(setup).getByRole('button', { name: 'Draw boundary' }))
    fireEvent.click(await within(setup).findByRole('button', { name: 'Mock draw boundary' }))
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    expect(within(setup).getByText('Step 3 of 3')).toBeInTheDocument()
    expect(within(setup).getByText(/^[\d,]+ acres$/)).toBeInTheDocument()
    expect(within(setup).queryByLabelText('Province / jurisdiction')).not.toBeInTheDocument()
    fireEvent.click(within(setup).getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(
      ([url, init]) => String(url) === '/api/fields' && init?.method === 'POST'
        && JSON.parse(String(init.body || '{}')).name === 'West quarter',
    )).toBe(true))
    await waitFor(() => expect(new URLSearchParams(window.location.hash.split('?')[1]).get('field')).toBe('field-context-1'))
  })

  it('retains the selected upload receipt and attributes through guided field creation', async () => {
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)
    const addField = screen.getByRole('button', { name: 'Add field' })
    await waitFor(() => expect(addField).toBeEnabled())
    fireEvent.click(addField)
    const setup = await screen.findByRole('dialog', { name: 'Add a field' })
    fireEvent.change(within(setup).getByLabelText('Field name'), { target: { value: 'Imported quarter' } })
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    fireEvent.change(within(setup).getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'fields.geojson', { type: 'application/geo+json' })] } })
    const selection = await within(setup).findByLabelText('Field in this file')
    fireEvent.change(selection, { target: { value: uploadPayload.feature_summaries[1].id } })
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    fireEvent.click(within(setup).getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => String(url) === '/api/fields' && init?.method === 'POST')).toBe(true))
    const call = fetchMock.mock.calls.find(([url, init]) => String(url) === '/api/fields' && init?.method === 'POST')!
    const body = JSON.parse(String(call[1]?.body))
    expect(body.boundaryImport.import_receipt).toEqual(uploadPayload.import_receipt)
    expect(body.boundaryImport.coordinate_reference).toEqual(uploadPayload.coordinate_reference)
    expect(body.boundaryImport.selected_feature.id).toBe(uploadPayload.feature_summaries[1].id)
    expect(body.boundaryImport.selected_feature.properties).toEqual(uploadPayload.feature_summaries[1].properties)
  })

  it('requires a drawn or imported polygon boundary in the wizard without pin or data-only shortcuts', async () => {
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)

    const addField = screen.getByRole('button', { name: 'Add field' })
    await waitFor(() => expect(addField).toBeEnabled())
    fireEvent.click(addField)
    const setup = await screen.findByRole('dialog', { name: 'Add a field' })
    fireEvent.change(within(setup).getByLabelText('Field name'), { target: { value: 'Boundary-only field' } })
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    expect(within(setup).queryByRole('button', { name: 'No location yet · data only' })).not.toBeInTheDocument()
    expect(within(setup).queryByRole('button', { name: /Place a pin/i })).not.toBeInTheDocument()
    expect(within(setup).getByRole('button', { name: 'Continue' })).toBeDisabled()

    fireEvent.click(await within(setup).findByRole('button', { name: 'Mock draw boundary' }))
    expect(within(setup).getByRole('button', { name: 'Continue' })).toBeEnabled()
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    fireEvent.click(within(setup).getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => String(url) === '/api/fields' && init?.method === 'POST')).toBe(true))
    const saveCall = fetchMock.mock.calls.find(([url, init]) => String(url) === '/api/fields' && init?.method === 'POST')
    expect(JSON.parse(String(saveCall?.[1]?.body || '{}'))).toMatchObject({
      name: 'Boundary-only field',
      geometry: expect.objectContaining({ kind: 'polygon' }),
    })
    await waitFor(() => expect(new URLSearchParams(window.location.hash.split('?')[1]).get('field')).toBe('field-context-1'))
  })

  it('loads a private reference only into browser memory from the Data tab', async () => {
    const fetchMock = installFetchMock()
    render(<OpenAgronomyApp />)
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Review' })).getByRole('button', { name: 'Data management' }))
    const input = await screen.findByLabelText('Choose private reference')
    fireEvent.change(input, {
      target: {
        files: [new File(['private note'], 'manitoba-note.txt', { type: 'text/plain' })],
      },
    })
    expect(await screen.findByText('manitoba-note.txt')).toBeInTheDocument()
    expect(screen.getByText(/1 excerpt · Session only/i)).toBeInTheDocument()
    expect(screen.queryByText(`SHA-256 ${'a'.repeat(64)}`)).not.toBeInTheDocument()
    expect(
      fetchMock.mock.calls.some(([url]) => String(url) === '/api/private-knowledge/inspect'),
    ).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: /Clear session references/i }))
    expect(screen.queryByText('manitoba-note.txt')).not.toBeInTheDocument()
  })

  it('presents field tools and prior turns as a focused map conversation', async () => {
    installConversationFetchMock()
    render(<OpenAgronomyApp />)

    await selectExample('central-alberta-barley', true)
    expect(await screen.findByRole('button', { name: 'Browse saved fields' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Check map context' })).not.toBeInTheDocument()
    expect(within(screen.getByRole('navigation', { name: 'Primary' })).getByRole('button', { name: 'Farms' })).toBeEnabled()

    const userText = await screen.findByText('Should I add nitrogen after this wet spring?')
    expect(userText.closest('article')).toHaveClass('user-message')
    const answerText = screen.getByText(/Check crop stage, application history, drainage/i)
    expect(answerText.closest('article')).toHaveClass('assistant-message')

    expect(within(answerText.closest('article') as HTMLElement).getByRole('button', { name: /Sources & checks/i })).toBeEnabled()
    expect(screen.queryByText(/^Context hash /)).not.toBeInTheDocument()
    expect(screen.queryByText('6 docs')).not.toBeInTheDocument()
    expect(screen.queryByText('Evidence checks')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Model settings')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Conversation' })).toBeInTheDocument()
    expect(screen.getByLabelText('Your question')).toHaveAttribute(
      'placeholder',
      'Describe an observation or ask about this field…',
    )
    fireEvent.click(within(answerText.closest('article') as HTMLElement).getByRole('button', { name: /Sources & checks/i }))
    expect(screen.getByRole('dialog', { name: 'Sources & checks' })).toBeInTheDocument()
    expect(await screen.findByText('Crop stress')).toHaveAttribute('title', 'fertility_diagnostic')
    expect(screen.getByText('Moderate')).toHaveAttribute('title', 'medium')
    expect(screen.getAllByText('6 retrieved').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('1 linked').length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText('0 matched')).not.toBeInTheDocument()
    const retrievedEvidenceDisclosure = screen.getAllByText('Retrieved context')
      .map(node => node.closest('details'))
      .find((node): node is HTMLDetailsElement => node instanceof HTMLDetailsElement)
    expect(retrievedEvidenceDisclosure).toBeDefined()
    expect(retrievedEvidenceDisclosure).not.toHaveAttribute('open')
    fireEvent.click(retrievedEvidenceDisclosure!.querySelector('summary')!)
    expect(retrievedEvidenceDisclosure).toHaveAttribute('open')
    expect(screen.queryByText('Showing 4 of 6 documents.')).not.toBeInTheDocument()
    for (let index = 1; index <= 6; index += 1) {
      expect(within(retrievedEvidenceDisclosure!).getByText(`Agronomy source ${index}`)).toBeInTheDocument()
    }
    expect(screen.queryByText('fertility_diagnostic')).not.toBeInTheDocument()
  })

  it('resets the current field chat to a fresh local conversation without deleting the saved history', async () => {
    installConversationFetchMock()
    render(<OpenAgronomyApp />)

    await selectExample('central-alberta-barley', true)
    expect(await screen.findByText('Should I add nitrogen after this wet spring?')).toBeInTheDocument()
    const input = screen.getByLabelText('Your question') as HTMLTextAreaElement
    fireEvent.change(input, { target: { value: 'Keep this only in the old draft.' } })
    fireEvent.click(screen.getByTestId('reset-chat'))

    await waitFor(() => {
      expect(screen.queryByText('Should I add nitrogen after this wet spring?')).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Plan a soil sample' })).toBeInTheDocument()
      expect(input).toHaveValue('')
    })
    expect(screen.getByTestId('reset-chat')).toBeEnabled()
  })

  it('keeps disconnected field work on-device and never presents the browser shell as an offline answer engine', async () => {
    installFetchMock()
    const firstRender = render(<OpenAgronomyApp />)

    expect(await screen.findByText('Connected')).toBeInTheDocument()
    const question = screen.getByLabelText('Your question')
    fireEvent.change(question, { target: { value: 'What should I inspect in the wet patch tomorrow?' } })
    fireEvent(window, new Event('offline'))

    expect(await screen.findByText('Server disconnected')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    expect(screen.getByText(/local server is unreachable/i)).toBeInTheDocument()

    firstRender.unmount()
    window.location.hash = '#analyze'
    installFetchMock()
    render(<OpenAgronomyApp />)

    expect(await screen.findByLabelText('Your question')).toHaveValue('What should I inspect in the wet patch tomorrow?')
  })

  it('rehydrates saved fields, chats, and model settings after an offline boot without losing the draft', async () => {
    const storedField = {
      id: 'field-recovered', field_context_id: 'field-recovered', name: 'Recovered field',
      crop: 'barley', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'none' }, regionalContext: '', createdAt: '2026-09-28T12:00:00Z',
      storageMode: 'account_workspace',
    }
    const savedSession = {
      session_id: 'session-recovered', title: 'Saved barley chat', turns_included: false,
      context: { field_context_id: 'field-recovered', field_conversation_key: 'field:field-recovered' },
      turns: [],
    }
    const modelConfig = {
      ...bootConfig,
      models: ['gemma-4-e2b-it'],
      model_profiles: [{ id: 'gemma-4-e2b-it', label: 'Gemma', role: 'answer', max_tokens: 640, local_ready: true }],
    }
    let serverAvailable = false
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (!serverAvailable) throw new Error('Failed to fetch')
      if (url === '/api/health') return jsonResponse({ status: 'ok' })
      if (url === '/api/sessions?include_archived=true&include_turns=false') return jsonResponse([savedSession])
      if (url === '/api/sessions/session-recovered') return jsonResponse({
        ...savedSession, turns_included: true,
        turns: [{ turn_id: 'turn-recovered', user_message: 'What did we inspect?', answer: 'We inspected the wet patch.', trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }],
      })
      if (url === '/api/configs') return jsonResponse(modelConfig)
      if (url === '/api/fields') return jsonResponse({ ...emptyDemoFields, fields: [storedField] })
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)
    window.localStorage.setItem('open-agronomy-agent.active-field.v1', 'field-recovered')
    render(<OpenAgronomyApp />)

    expect(await screen.findByText('Server disconnected')).toBeInTheDocument()
    const question = screen.getByLabelText('Your question')
    fireEvent.change(question, { target: { value: 'Inspect the wet patch tomorrow.' } })
    serverAvailable = true
    fireEvent.click(screen.getByRole('button', { name: 'Retry local runtime' }))

    expect(await screen.findByText('Connected')).toBeInTheDocument()
    expect(question).toHaveValue('Inspect the wet patch tomorrow.')
    expect(await screen.findByRole('heading', { name: 'Questions · Recovered field' })).toBeInTheDocument()
    expect(screen.getByText('What did we inspect?')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Saved conversations' })).toHaveTextContent('Saved barley chat')
    fireEvent.click(screen.getByLabelText('Model settings'))
    expect(screen.getByRole('radio', { name: 'Gemma Ready on this device' })).toBeChecked()
    expect(fetchMock.mock.calls.map(([url]) => String(url))).toEqual(expect.arrayContaining([
      '/api/health', '/api/sessions?include_archived=true&include_turns=false', '/api/configs', '/api/fields',
    ]))
  })

  it('keeps the runtime unavailable when a recovery workspace read fails after health succeeds', async () => {
    let serverAvailable = false
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (!serverAvailable) throw new Error('Failed to fetch')
      if (url === '/api/health') return jsonResponse({ status: 'ok' })
      if (url === '/api/configs') throw new Error('Failed to fetch configs')
      if (url === '/api/sessions?include_archived=true&include_turns=false') return jsonResponse([])
      if (url === '/api/fields') return jsonResponse(emptyDemoFields)
      return jsonResponse({})
    }))
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Server disconnected')).toBeInTheDocument()
    serverAvailable = true
    fireEvent.click(screen.getByRole('button', { name: 'Retry local runtime' }))
    expect(await screen.findByText('Failed to fetch configs')).toBeInTheDocument()
    expect(screen.getByText('Server disconnected')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
  })

  it('does not apply a delayed recovery transcript after the user switches fields and edits a draft', async () => {
    const field = (id: string, name: string) => ({
      id, field_context_id: id, name, crop: 'barley', region: 'Alberta', jurisdiction: 'Alberta',
      acres: '', concern: '', notes: '', geometry: { kind: 'none' }, regionalContext: '',
      createdAt: '2026-09-28T12:00:00Z', storageMode: 'account_workspace',
    })
    const fields = [field('field-a', 'Field A'), field('field-b', 'Field B')]
    const listed = fields.map((item) => ({
      session_id: `chat-${item.id}`, title: `Chat ${item.name}`, turns_included: false, turns: [],
      context: { field_context_id: item.id, field_conversation_key: `field:${item.id}` },
    }))
    const baseFetch = installFetchMock({ ...emptyDemoFields, fields }, uploadPayload, listed)
    const baseImplementation = baseFetch.getMockImplementation()!
    let resolveDelayedRecovery: ((response: Response) => void) | undefined
    let fieldAReads = 0
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/health') return jsonResponse({ status: 'ok' })
      const id = url.match(/^\/api\/sessions\/(chat-field-[ab])$/)?.[1]
      if (id) {
        const item = listed.find((candidate) => candidate.session_id === id)!
        const detail = jsonResponse({ ...item, turns_included: true, turns: [{
          turn_id: `${id}-turn`, user_message: `Question ${id}`, answer: `Answer ${id}`,
          trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
        }] })
        if (id === 'chat-field-a' && ++fieldAReads === 2) {
          return new Promise<Response>((resolve) => { resolveDelayedRecovery = resolve })
        }
        return detail
      }
      return baseImplementation(input, init)
    })
    window.localStorage.setItem('open-agronomy-agent.active-field.v1', 'field-a')
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Answer chat-field-a')).toBeInTheDocument()

    fireEvent(window, new Event('offline'))
    expect(await screen.findByText('Server disconnected')).toBeInTheDocument()
    fireEvent(window, new Event('online'))
    await waitFor(() => expect(resolveDelayedRecovery).toBeDefined())

    fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: 'field-b' } })
    expect(await screen.findByText('Answer chat-field-b')).toBeInTheDocument()
    const question = screen.getByLabelText('Your question')
    fireEvent.change(question, { target: { value: 'Keep these notes for Field B.' } })
    await act(async () => { resolveDelayedRecovery!(jsonResponse({ ...listed[0], turns_included: true, turns: [{
      turn_id: 'chat-field-a-turn', user_message: 'Question chat-field-a', answer: 'Answer chat-field-a',
      trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
    }] })) })

    expect(await screen.findByText('Connected')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Active field' })).toHaveValue('field-b')
    expect(screen.getByRole('combobox', { name: 'Saved conversations' })).toHaveValue('chat-field-b')
    expect(screen.getByText('Answer chat-field-b')).toBeInTheDocument()
    expect(screen.queryByText('Answer chat-field-a')).not.toBeInTheDocument()
    expect(question).toHaveValue('Keep these notes for Field B.')
  })

  it('keeps a newly selected chat when an earlier recovery transcript arrives late', async () => {
    const listed = [
      { session_id: 'chat-old', title: 'Old chat', turns_included: false, turns: [], context: { field_conversation_key: 'general' } },
      { session_id: 'chat-new', title: 'New chat', turns_included: false, turns: [], context: { field_conversation_key: 'general:chat:new' } },
    ]
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, listed)
    const baseImplementation = baseFetch.getMockImplementation()!
    let oldReads = 0
    let resolveDelayedRecovery: ((response: Response) => void) | undefined
    const detail = (id: string) => jsonResponse({
      ...listed.find((item) => item.session_id === id), turns_included: true,
      turns: [{ turn_id: `${id}-turn`, user_message: `Question ${id}`, answer: `Answer ${id}`,
        trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }],
    })
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/health') return jsonResponse({ status: 'ok' })
      if (url === '/api/sessions/chat-old' && ++oldReads === 2) {
        return new Promise<Response>((resolve) => { resolveDelayedRecovery = resolve })
      }
      if (url === '/api/sessions/chat-old' || url === '/api/sessions/chat-new') return detail(url.split('/').pop()!)
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Answer chat-old')).toBeInTheDocument()

    fireEvent(window, new Event('offline'))
    expect(await screen.findByText('Server disconnected')).toBeInTheDocument()
    fireEvent(window, new Event('online'))
    await waitFor(() => expect(resolveDelayedRecovery).toBeDefined())
    fireEvent.change(screen.getByRole('combobox', { name: 'Saved conversations' }), { target: { value: 'chat-new' } })
    expect(await screen.findByText('Answer chat-new')).toBeInTheDocument()
    await act(async () => { resolveDelayedRecovery!(detail('chat-old')) })

    expect(await screen.findByText('Connected')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Saved conversations' })).toHaveValue('chat-new')
    expect(screen.getByText('Answer chat-new')).toBeInTheDocument()
    expect(screen.queryByText('Answer chat-old')).not.toBeInTheDocument()
  })

  it('surfaces unreadable local field data and preserves it for explicit recovery', async () => {
    const privateRaw = '{unreadable west-field draft after storm'
    window.localStorage.setItem(PHASE6_CHAT_DRAFT_STORAGE_KEY, privateRaw)
    installFetchMock()
    render(<OpenAgronomyApp />)

    expect(await screen.findByText('Connected')).toBeInTheDocument()
    const notice = await screen.findByTestId('offline-storage-recovery-notice')
    expect(notice).toHaveTextContent('Unreadable local data was preserved')
    expect(notice).toHaveTextContent('Download recovery file')
    expect(notice).not.toHaveTextContent('west-field draft after storm')
    expect(window.localStorage.getItem(PHASE6_CHAT_DRAFT_STORAGE_KEY)).toBeNull()
    expect(window.localStorage.getItem(PHASE6_OFFLINE_STORAGE_QUARANTINE_KEY)).toContain(privateRaw)
  })

  it('keeps conversation history isolated to the selected field', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions?include_archived=true&include_turns=false') {
        return jsonResponse([
          {
            session_id: 'session-bc',
            context: { field_conversation_key: 'sample:central-alberta-barley' },
            turns: [{
              turn_id: 'turn-bc',
              user_message: 'BC field history only',
              answer: 'BC field answer',
              trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
            }],
          },
          {
            session_id: 'session-sk',
            context: { field_conversation_key: 'sample:regina-thematic-soil' },
            turns: [{
              turn_id: 'turn-sk',
              user_message: 'Saskatchewan field history only',
              answer: 'Saskatchewan field answer',
              trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
            }],
          },
        ])
      }
      if (url === '/api/configs') return jsonResponse(bootConfig)
      if (url === '/api/tools/public-adapter-readiness') return jsonResponse(adapterReadiness)
      if (url === '/api/fields') return jsonResponse(emptyDemoFields)
      if (url === '/api/geo/priors') {
        const body = JSON.parse(String(init?.body || '{}'))
        const firstLongitude = body.geometry?.coordinates?.[0]?.[0]?.[0]
        return jsonResponse(firstLongitude < -110 ? abPriors : skPriors)
      }
      if (url === '/api/tools/aafc-nasdi-agroclimate') return jsonResponse(nasdiConditions)
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<OpenAgronomyApp />)

    await selectExample('central-alberta-barley', true)
    expect(await screen.findByText('BC field history only')).toBeInTheDocument()
    expect(screen.queryByText('Saskatchewan field history only')).not.toBeInTheDocument()

    await selectActiveField('sample:regina-thematic-soil')
    expect(await screen.findByText('Saskatchewan field history only')).toBeInTheDocument()
    expect(screen.queryByText('BC field history only')).not.toBeInTheDocument()
  })

  it('reopens saved general and current-field chats without rebinding their scope, including after reload', async () => {
    const savedField = {
      id: 'field-saved', field_context_id: 'field-saved', name: 'Saved field',
      crop: 'canola', region: 'Alberta', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'none' }, regionalContext: '', geoPriors: null,
      sourceBoundary: 'Regional context is not field truth.', createdAt: '2026-07-20T12:00:00Z',
      storageMode: 'account_workspace',
    }
    const session = (id: string, key: string, title: string) => ({
      session_id: id, title, context: { field_conversation_key: key,
        ...(key.startsWith('field:field-saved') ? { field_context_id: 'field-saved' } : {}) },
      turns_included: false, turns: [], created_at: '2026-09-27T12:00:00Z',
    })
    const listed = [
      session('general-one', 'general', 'First general'),
      session('general-two', 'general:chat:second', 'Second general'),
      session('field-one', 'field:field-saved', 'First field'),
      session('field-two', 'field:field-saved:chat:second', 'Second field'),
      session('other-field', 'field:elsewhere', 'Other field'),
    ]
    const baseFetch = installFetchMock({ ...emptyDemoFields, fields: [savedField] }, uploadPayload, listed)
    const baseImplementation = baseFetch.getMockImplementation()!
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const id = String(input).match(/^\/api\/sessions\/([^/]+)$/)?.[1]
      if (id) {
        const item = listed.find(candidate => candidate.session_id === id)!
        return jsonResponse({ ...item, turns_included: true, turns: [{
          turn_id: `${id}-turn`, user_message: `Question ${id}`, answer: `Answer ${id}`,
          trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
        }] })
      }
      return baseImplementation(input, init)
    })
    const first = render(<OpenAgronomyApp />)
    expect(await screen.findByText('Answer general-one')).toBeInTheDocument()
    const picker = screen.getByRole('combobox', { name: 'Saved conversations' })
    expect(within(picker).getByRole('group', { name: 'General' })).toHaveTextContent('Second general')
    expect(within(picker).queryByText('Other field')).not.toBeInTheDocument()
    fireEvent.change(picker, { target: { value: 'general-two' } })
    expect(await screen.findByText('Answer general-two')).toBeInTheDocument()
    expect(screen.queryByText('Answer general-one')).not.toBeInTheDocument()

    await selectActiveField('field-saved')
    expect(await screen.findByText('Answer field-one')).toBeInTheDocument()
    const fieldPicker = screen.getByRole('combobox', { name: 'Saved conversations' })
    expect(within(fieldPicker).getByRole('group', { name: 'Current field · Saved field' })).toHaveTextContent('Second field')
    expect(within(fieldPicker).queryByText('Other field')).not.toBeInTheDocument()
    fireEvent.change(fieldPicker, { target: { value: 'field-two' } })
    expect(await screen.findByText('Answer field-two')).toBeInTheDocument()
    expect(screen.queryByText('Answer general-two')).not.toBeInTheDocument()

    first.unmount()
    render(<OpenAgronomyApp />)
    openPrimaryPage('Map')
    expect(await screen.findByText('Answer field-two')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Saved conversations' })).toHaveValue('field-two')
  })

  it.each([
    { label: 'identical dates', titles: ['What seed rate should I use?', 'What seed rate should I use?'], timestamp: '2026-11-12T12:00:00Z' },
    { label: 'missing dates and a suffix already in a title', titles: ['', 'General chat', 'General chat · Chat 1'], timestamp: undefined },
    { label: 'invalid dates and a suffix already in a title', titles: ['', 'General chat', 'General chat · Chat 1'], timestamp: 'unknown' },
  ])('distinguishes saved chats with $label while reopening each original conversation', async ({ titles, timestamp }) => {
    const listed = titles.map((title, index) => ({
      session_id: `chat-${index}`, title,
      context: { field_conversation_key: index === 0 ? 'general' : `general:chat:${index}` },
      turns_included: false, turns: [], created_at: timestamp,
    }))
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, listed)
    const baseImplementation = baseFetch.getMockImplementation()!
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const id = String(input).match(/^\/api\/sessions\/([^/]+)$/)?.[1]
      const session = listed.find(item => item.session_id === id)
      return session ? jsonResponse({ ...session, turns_included: true,
        turns: [{ turn_id: `${id}-turn`, user_message: `Question ${id}`, answer: `Original answer ${id}`, trace: {} }],
      }) : baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Original answer chat-0')).toBeInTheDocument()
    const picker = screen.getByRole('combobox', { name: 'Saved conversations' })
    const options = within(picker).getAllByRole('option').filter(option => (option as HTMLOptionElement).value.startsWith('chat-'))
    expect(options).toHaveLength(titles.length)
    expect(new Set(options.map(option => option.textContent)).size).toBe(titles.length)
    for (const session of listed.slice(1).concat(listed[0])) {
      fireEvent.change(picker, { target: { value: session.session_id } })
      expect(await screen.findByText(`Original answer ${session.session_id}`)).toBeInTheDocument()
    }
  })

  it('ignores a delayed conversation detail after selecting another saved chat', async () => {
    const listed = [
      { session_id: 'slow', title: 'Slow general', context: { field_conversation_key: 'general' }, turns_included: false, turns: [] },
      { session_id: 'fast', title: 'Fast general', context: { field_conversation_key: 'general:chat:fast' }, turns_included: false, turns: [] },
    ]
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, listed)
    const baseImplementation = baseFetch.getMockImplementation()!
    let releaseSlow!: (value: Response) => void
    const slowResponse = new Promise<Response>(resolve => { releaseSlow = resolve })
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/slow') return slowResponse
      if (url === '/api/sessions/fast') return jsonResponse({ ...listed[1], turns_included: true,
        turns: [{ turn_id: 'fast-turn', user_message: 'Fast question', answer: 'Fast answer', trace: {} }] })
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/slow')).toBe(true))
    fireEvent.change(screen.getByRole('combobox', { name: 'Saved conversations' }), { target: { value: 'fast' } })
    expect(await screen.findByText('Fast answer')).toBeInTheDocument()
    await act(async () => {
      releaseSlow(jsonResponse({ ...listed[0], turns_included: true,
        turns: [{ turn_id: 'slow-turn', user_message: 'Slow question', answer: 'Slow answer', trace: {} }] }))
      await slowResponse
    })
    expect(screen.getByText('Fast answer')).toBeInTheDocument()
    expect(screen.queryByText('Slow answer')).not.toBeInTheDocument()
  })

  it('positions a newly loaded answer at its opening instead of its tail', async () => {
    let releaseSessions!: (response: Response) => void
    const sessionsResponse = new Promise<Response>((resolve) => {
      releaseSessions = resolve
    })
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      if (url === '/api/sessions?include_archived=true&include_turns=false') return sessionsResponse
      if (url === '/api/configs') return jsonResponse(bootConfig)
      if (url === '/api/tools/public-adapter-readiness') return jsonResponse(adapterReadiness)
      if (url === '/api/fields') return jsonResponse(emptyDemoFields)
      if (url === '/api/geo/priors') return jsonResponse(abPriors)
      if (url === '/api/tools/aafc-nasdi-agroclimate') return jsonResponse(nasdiConditions)
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)
    const frames: Array<FrameRequestCallback | null> = []
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      frames.push(callback)
      return frames.length
    })
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => { frames[id - 1] = null })

    const { container } = render(<OpenAgronomyApp />)
    releaseSessions(jsonResponse([
      {
        session_id: 'session-long-answer',
        context: { field_conversation_key: 'sample:central-alberta-barley' },
        turns: [
          {
            turn_id: 'turn-long-answer',
            user_message: 'What should I do first?',
            answer: 'Start with the field observation, then use the evidence to narrow the decision.',
            trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
          },
        ],
      },
    ]))

    await selectExample('central-alberta-barley', true)

    const answer = await screen.findByText(/Start with the field observation/i)
    const conversation = container.querySelector('.conversation-thread') as HTMLDivElement
    let scrollTop = 320
    Object.defineProperty(conversation, 'scrollTop', {
      configurable: true,
      get: () => scrollTop,
      set: (value: number) => { scrollTop = value },
    })
    conversation.getBoundingClientRect = () => ({ top: 100 } as DOMRect)
    const assistantMessage = answer.closest('article') as HTMLElement
    assistantMessage.getBoundingClientRect = () => ({ top: 248 } as DOMRect)
    await waitFor(() => expect(frames.length).toBeGreaterThan(0))
    // Drain the queued layout pass after the chat remounts with the selected field history.
    frames.splice(0).forEach((callback) => callback?.(0))

    expect(scrollTop).toBe(460)
  })

  it('reveals the complete older conversation on request', async () => {
    const turns = Array.from({ length: 26 }, (_, index) => ({
      turn_id: `turn-${index + 1}`,
      user_message: `Question ${index + 1}`,
      answer: `Answer ${index + 1}`,
      trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
    }))
    installFetchMock(emptyDemoFields, uploadPayload, [{
      session_id: 'session-long',
      context: { field_conversation_key: 'general' },
      turns,
    }])
    render(<OpenAgronomyApp />)

    expect(await screen.findByText('Answer 26')).toBeInTheDocument()
    expect(screen.queryByText('Answer 1')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show earlier messages' }))
    expect(screen.getByText('Question 1')).toBeInTheDocument()
    expect(screen.getByText('Answer 1')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show earlier messages' })).not.toBeInTheDocument()
  })

  it('keeps unsent question drafts with their own saved field', async () => {
    const baseField = {
      crop: 'canola', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'point', point: { lat: 53.3, lon: -113.6 } },
      regionalContext: '', geoPriors: null, sourceBoundary: 'Regional context is not field truth.',
      createdAt: '2026-07-20T12:00:00Z', storageMode: 'account_workspace',
    }
    installFetchMock({ ...emptyDemoFields, fields: [
      { ...baseField, id: 'field-north', field_context_id: 'field-north', name: 'North field' },
      { ...baseField, id: 'field-south', field_context_id: 'field-south', name: 'South field' },
    ] })
    render(<OpenAgronomyApp />)

    await selectActiveField('field-north')
    const question = screen.getByLabelText('Your question')
    fireEvent.change(question, { target: { value: 'North-only scouting note' } })
    await selectActiveField('field-south')
    await waitFor(() => expect(screen.getByLabelText('Your question')).toHaveValue(''))
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'South-only soil note' } })
    await selectActiveField('field-north')
    await waitFor(() => expect(screen.getByLabelText('Your question')).toHaveValue('North-only scouting note'))
    expect(screen.getByLabelText('Your question')).not.toHaveValue('South-only soil note')
  })

  it('preserves an interrupted question without sending the same turn twice', async () => {
    const baseFetch = installFetchMock()
    const baseImplementation = baseFetch.getMockImplementation()!
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions' && init?.method === 'POST') {
        return jsonResponse({ session_id: 'session-interrupted', context: { field_conversation_key: 'general' }, turns: [] })
      }
      if (url === '/api/sessions/session-interrupted/turns/stream' && init?.method === 'POST') {
        return { ok: true, status: 200, body: null, text: async () => 'event: generation.token\ndata: {"token":"Partial"}\n\n' } as Response
      }
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    const question = screen.getByLabelText('Your question')
    fireEvent.change(question, { target: { value: 'What changed in the wet patch?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('The connection ended before the answer receipt arrived')
    expect(question).toHaveValue('What changed in the wet patch?')
    expect(baseFetch.mock.calls.filter(([url, init]) =>
      String(url) === '/api/sessions/session-interrupted/turns/stream' && init?.method === 'POST',
    )).toHaveLength(1)
    expect(screen.queryByText('Partial')).not.toBeInTheDocument()
  })

  it('refreshes before retry and reuses the operation ID for the same submitted payload', async () => {
    const session = { session_id: 'session-retry', turns_included: true,
      context: { field_conversation_key: 'general' }, turns: [] }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [session])
    const baseImplementation = baseFetch.getMockImplementation()!
    let posts = 0
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/session-retry') return jsonResponse(session)
      if (url === '/api/sessions/session-retry/turns/stream' && init?.method === 'POST') {
        posts += 1
        if (posts === 1) return { ok: true, status: 200, body: null, text: async () => '' } as Response
        const request = JSON.parse(String(init.body || '{}'))
        const turn = { turn_id: 'retried-turn', user_message: request.message, answer: 'One saved answer',
          metadata: { client_operation_id: request.client_operation_id },
          trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }
        return { ok: true, status: 200, body: null,
          text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn_id: turn.turn_id, turn })}\n\n` } as Response
      }
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Can I review this field?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('connection ended before the answer receipt arrived')
    expect(baseFetch.mock.calls.filter(([url]) => String(url) === '/api/sessions/session-retry')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(posts).toBe(2))
    expect(await screen.findByText('One saved answer')).toBeInTheDocument()
    const submitted = baseFetch.mock.calls.filter(([url, init]) =>
      String(url) === '/api/sessions/session-retry/turns/stream' && init?.method === 'POST')
      .map(([, init]) => JSON.parse(String(init?.body || '{}')))
    expect(submitted).toHaveLength(2)
    expect(submitted[0].client_operation_id).toMatch(/^[0-9a-f-]{36}$/)
    expect(submitted[1].client_operation_id).toBe(submitted[0].client_operation_id)
    expect(baseFetch.mock.calls.filter(([url]) => String(url) === '/api/sessions/session-retry')).toHaveLength(1)
    expect(screen.getAllByText('One saved answer')).toHaveLength(1)
  })

  it('reconciles unresolved operation IDs at the memory bound before allowing another distinct request', async () => {
    const session = { session_id: 'session-unresolved', turns_included: true,
      context: { field_conversation_key: 'general' }, turns: [] }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [session])
    const baseImplementation = baseFetch.getMockImplementation()!
    let posts = 0
    let refreshes = 0
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/session-unresolved') {
        refreshes += 1
        return jsonResponse(session)
      }
      if (url === '/api/sessions/session-unresolved/turns/stream' && init?.method === 'POST') {
        posts += 1
        return { ok: true, status: 200, body: null, text: async () => '' } as Response
      }
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    for (let index = 0; index < 8; index += 1) {
      fireEvent.change(screen.getByLabelText('Your question'), { target: { value: `Unresolved question ${index}` } })
      fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
      await waitFor(() => expect(posts).toBe(index + 1))
      expect(await screen.findByRole('alert')).toHaveTextContent('connection ended before the answer receipt arrived')
    }
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Ninth question' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Eight earlier requests still have no saved answer receipt')
    expect(refreshes).toBe(1)
    expect(posts).toBe(8)
    const firstOperation = JSON.parse(String(baseFetch.mock.calls.find(([url, init]) =>
      String(url) === '/api/sessions/session-unresolved/turns/stream' && init?.method === 'POST')?.[1]?.body || '{}')).client_operation_id
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Unresolved question 0' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(posts).toBe(9))
    const retryOperation = JSON.parse(String(baseFetch.mock.calls.filter(([url, init]) =>
      String(url) === '/api/sessions/session-unresolved/turns/stream' && init?.method === 'POST').at(-1)?.[1]?.body || '{}')).client_operation_id
    expect(retryOperation).toBe(firstOperation)
  })

  it('rejects a completed turn carrying a different session identity', async () => {
    const session = { session_id: 'session-bound', turns_included: true,
      context: { field_conversation_key: 'general' }, turns: [] }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [session])
    const baseImplementation = baseFetch.getMockImplementation()!
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/sessions/session-bound/turns/stream' && init?.method === 'POST') {
        return { ok: true, status: 200, body: null,
          text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn_id: 'wrong-turn', turn: {
            turn_id: 'wrong-turn', session_id: 'another-session', user_message: 'Bound question', answer: 'Wrong session answer',
          } })}\n\n` } as Response
      }
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Bound question' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('answer receipt belongs to a different request')
    expect(screen.queryByText('Wrong session answer')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Your question')).toHaveValue('Bound question')
  })

  it('ignores late stream events after switching fields and reloads the saved source conversation', async () => {
    const baseField = {
      crop: 'canola', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'point', point: { lat: 53.3, lon: -113.6 } }, regionalContext: '',
      geoPriors: null, sourceBoundary: 'Regional context is not field truth.',
      createdAt: '2026-07-20T12:00:00Z', storageMode: 'account_workspace',
    }
    const alpha = { session_id: 'session-alpha-stream', turns_included: true,
      context: { field_context_id: 'field-alpha-stream', field_conversation_key: 'field:field-alpha-stream' }, turns: [] }
    const beta = { session_id: 'session-beta-stream', turns_included: true,
      context: { field_context_id: 'field-beta-stream', field_conversation_key: 'field:field-beta-stream' }, turns: [] }
    const baseFetch = installFetchMock({ ...emptyDemoFields, fields: [
      { ...baseField, id: 'field-alpha-stream', field_context_id: 'field-alpha-stream', name: 'Alpha stream field' },
      { ...baseField, id: 'field-beta-stream', field_context_id: 'field-beta-stream', name: 'Beta stream field' },
    ] }, uploadPayload, [alpha, beta])
    const baseImplementation = baseFetch.getMockImplementation()!
    let controller!: ReadableStreamDefaultController<Uint8Array>
    const stream = new ReadableStream<Uint8Array>({ start(value) { controller = value } })
    const encode = (event: string, payload: unknown) => new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)
    let savedAlphaTurns: Array<Record<string, unknown>> = []
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/session-alpha-stream/turns/stream' && init?.method === 'POST') {
        return { ok: true, status: 200, body: stream, text: async () => '' } as Response
      }
      if (url === '/api/sessions/session-alpha-stream') return jsonResponse({ ...alpha, turns: savedAlphaTurns })
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    await selectActiveField('field-alpha-stream')
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Alpha-only question' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-alpha-stream/turns/stream')).toBe(true))
    await act(async () => { controller.enqueue(encode('generation.token', { token: 'Early alpha draft' })) })
    expect(screen.getByText('Early alpha draft')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Active field'), { target: { value: 'field-beta-stream' } })
    expect(screen.getByLabelText('Active field')).toHaveValue('field-beta-stream')
    expect(screen.queryByText('Early alpha draft')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Beta-only question' } })
    expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled()
    const requestBody = JSON.parse(String(baseFetch.mock.calls.find(([url]) =>
      String(url) === '/api/sessions/session-alpha-stream/turns/stream')?.[1]?.body || '{}'))
    const savedTurn = { turn_id: 'alpha-delayed-turn', user_message: 'Alpha-only question',
      answer: 'Saved alpha answer', metadata: { client_operation_id: requestBody.client_operation_id },
      trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }
    fireEvent.change(screen.getByLabelText('Active field'), { target: { value: 'field-alpha-stream' } })
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-alpha-stream')).toBe(true))
    expect(screen.queryByText('Saved alpha answer')).not.toBeInTheDocument()
    savedAlphaTurns = [savedTurn]
    await act(async () => {
      controller.enqueue(encode('progress.step', { label: 'Late alpha progress', progress: 90 }))
      controller.enqueue(encode('generation.token', { token: 'Late alpha token' }))
      controller.enqueue(encode('answer.completed', { turn_id: savedTurn.turn_id, turn: savedTurn }))
      controller.enqueue(encode('error', { message: 'Late alpha error' }))
      controller.close()
    })
    expect(screen.queryByText('Late alpha token')).not.toBeInTheDocument()
    expect(screen.queryByText('Late alpha error')).not.toBeInTheDocument()
    expect(await screen.findByText('Saved alpha answer')).toBeInTheDocument()
    expect(screen.queryByText('Late alpha error')).not.toBeInTheDocument()
  })

  it('keeps a new chat working when the previous stream finishes late', async () => {
    const oldSession = { session_id: 'session-old-stream', turns_included: true,
      context: { field_conversation_key: 'general' }, turns: [] }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [oldSession])
    const baseImplementation = baseFetch.getMockImplementation()!
    let oldController!: ReadableStreamDefaultController<Uint8Array>
    let newController!: ReadableStreamDefaultController<Uint8Array>
    const oldStream = new ReadableStream<Uint8Array>({ start(value) { oldController = value } })
    const newStream = new ReadableStream<Uint8Array>({ start(value) { newController = value } })
    const encode = (event: string, payload: unknown) => new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions' && init?.method === 'POST') {
        const payload = JSON.parse(String(init.body || '{}'))
        return jsonResponse({ session_id: 'session-new-stream', context: payload.context, turns: [] })
      }
      if (url === '/api/sessions/session-old-stream/turns/stream') {
        return { ok: true, status: 200, body: oldStream, text: async () => '' } as Response
      }
      if (url === '/api/sessions/session-new-stream/turns/stream') {
        return { ok: true, status: 200, body: newStream, text: async () => '' } as Response
      }
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Old question' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-old-stream/turns/stream')).toBe(true))
    fireEvent.click(screen.getByTestId('reset-chat'))
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'New question' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-new-stream/turns/stream')).toBe(true))
    await act(async () => {
      oldController.enqueue(encode('progress.step', { label: 'Old progress', progress: 90 }))
      oldController.enqueue(encode('generation.token', { token: 'Old token' }))
      oldController.enqueue(encode('answer.completed', { turn: { turn_id: 'old-late', user_message: 'Old question', answer: 'Old answer' } }))
      oldController.enqueue(encode('error', { message: 'Old error' }))
      oldController.close()
    })
    expect(screen.getAllByText('New question').length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: 'Working' })).toBeDisabled()
    expect(screen.queryByText('Old answer')).not.toBeInTheDocument()
    expect(screen.queryByText('Old token')).not.toBeInTheDocument()
    expect(screen.queryByText('Old error')).not.toBeInTheDocument()
    await act(async () => {
      newController.enqueue(encode('answer.completed', { turn: {
        turn_id: 'new-completed', user_message: 'New question', answer: 'New answer',
        trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
      } }))
      newController.close()
    })
    expect(await screen.findByText('New answer')).toBeInTheDocument()
    expect(screen.queryByText('Old answer')).not.toBeInTheDocument()
  })

  it('cancels an unread response body when the user leaves before fetch resolves', async () => {
    const session = { session_id: 'session-late-response', turns_included: true,
      context: { field_conversation_key: 'general' }, turns: [] }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [session])
    const baseImplementation = baseFetch.getMockImplementation()!
    let releaseResponse!: (response: Response) => void
    const pendingResponse = new Promise<Response>(resolve => { releaseResponse = resolve })
    const cancel = vi.fn(async () => {})
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/sessions/session-late-response/turns/stream' && init?.method === 'POST') {
        return pendingResponse
      }
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Question before switch' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-late-response/turns/stream')).toBe(true))
    fireEvent.click(screen.getByTestId('reset-chat'))
    await act(async () => {
      releaseResponse({ ok: true, status: 200, body: { cancel }, text: async () => '' } as unknown as Response)
      await pendingResponse
    })
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('Question before switch')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('ignores a delayed conversation refresh after switching fields or starting a new chat', async () => {
    const baseField = {
      crop: 'canola', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'point', point: { lat: 53.3, lon: -113.6 } }, regionalContext: '',
      geoPriors: null, sourceBoundary: 'Regional context is not field truth.',
      createdAt: '2026-07-20T12:00:00Z', storageMode: 'account_workspace',
    }
    const session = (id: string, fieldId: string, answer: string) => ({
      session_id: id, turns_included: true,
      context: { field_context_id: fieldId, field_conversation_key: `field:${fieldId}` },
      turns: [{ turn_id: `${id}-turn`, user_message: `${fieldId} question`, answer,
        trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }],
    })
    const alpha = session('session-alpha', 'field-alpha', 'Alpha field answer')
    const beta = session('session-beta', 'field-beta', 'Beta field answer')
    const baseFetch = installFetchMock({ ...emptyDemoFields, fields: [
      { ...baseField, id: 'field-alpha', field_context_id: 'field-alpha', name: 'Alpha field' },
      { ...baseField, id: 'field-beta', field_context_id: 'field-beta', name: 'Beta field' },
    ] }, uploadPayload, [alpha, beta])
    const baseImplementation = baseFetch.getMockImplementation()!
    let releaseAlpha!: (value: Response) => void
    let releaseBeta!: (value: Response) => void
    const pendingAlpha = new Promise<Response>(resolve => { releaseAlpha = resolve })
    const pendingBeta = new Promise<Response>(resolve => { releaseBeta = resolve })
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/sessions/session-alpha') return pendingAlpha
      if (String(input) === '/api/sessions/session-beta') return pendingBeta
      return baseImplementation(input, init)
    })
    render(<OpenAgronomyApp />)
    await selectActiveField('field-alpha')
    expect(await screen.findByText('Alpha field answer')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Refresh conversation' }))
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-alpha')).toBe(true))

    await selectActiveField('field-beta')
    expect(await screen.findByText('Beta field answer')).toBeInTheDocument()
    await act(async () => {
      releaseAlpha(jsonResponse({ ...alpha, turns: [{ ...alpha.turns[0], answer: 'Late Alpha overwrite' }] }))
      await pendingAlpha
    })
    expect(screen.queryByText('Late Alpha overwrite')).not.toBeInTheDocument()
    expect(screen.getByText('Beta field answer')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Refresh conversation' }))
    await waitFor(() => expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-beta')).toBe(true))
    fireEvent.click(screen.getByTestId('reset-chat'))
    await act(async () => {
      releaseBeta(jsonResponse({ ...beta, turns: [{ ...beta.turns[0], answer: 'Late Beta overwrite' }] }))
      await pendingBeta
    })
    expect(screen.queryByText('Late Beta overwrite')).not.toBeInTheDocument()
    expect(screen.queryByText('Beta field answer')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Plan a soil sample' })).toBeInTheDocument()
  })

  it('skips turn hydration without a selected session and hydrates a selected summary before asking', async () => {
    const staleSummary = {
      session_id: 'session-sample-only', turns_included: false,
      context: { field_conversation_key: 'sample:central-alberta-barley' }, turns: [],
    }
    const noSelectionFetch = installFetchMock(emptyDemoFields, uploadPayload, [staleSummary])
    const firstRender = render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    expect(screen.getByRole('button', { name: 'Plan a soil sample' })).toBeInTheDocument()
    expect(noSelectionFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-sample-only')).toBe(false)
    firstRender.unmount()

    const selectedSummary = { session_id: 'session-general-summary', turns_included: false,
      context: { field_conversation_key: 'general' }, turns: [] }
    const selectedFetch = installFetchMock(emptyDemoFields, uploadPayload, [selectedSummary])
    const selectedImplementation = selectedFetch.getMockImplementation()!
    let releaseSelected!: (value: Response) => void
    const pendingSelected = new Promise<Response>(resolve => { releaseSelected = resolve })
    selectedFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input) === '/api/sessions/session-general-summary'
        ? pendingSelected
        : selectedImplementation(input, init))
    render(<OpenAgronomyApp />)
    await waitFor(() => expect(selectedFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-general-summary')).toBe(true))
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Is the summary ready?' } })
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    releaseSelected(jsonResponse({ ...selectedSummary, turns: [{ turn_id: 'turn-hydrated',
      user_message: 'Prior general question', answer: 'Hydrated prior answer',
      trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }] }))
    expect(await screen.findByText('Hydrated prior answer')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled()
  })

  it('restores the selected general new chat and its unsent draft after reload', async () => {
    const oldSession = { session_id: 'session-old-general', turns_included: true,
      context: { field_conversation_key: 'general' },
      turns: [{ turn_id: 'old-turn', user_message: 'Old general question', answer: 'Old general answer',
        trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }] }
    const fetchMock = installFetchMock(emptyDemoFields, uploadPayload, [oldSession])
    const baseImplementation = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/sessions' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body || '{}'))
        return jsonResponse({ session_id: 'session-new-general', context: body.context, turns: [] })
      }
      if (String(input) === '/api/sessions/session-new-general/turns/stream' && init?.method === 'POST') {
        return { ok: true, status: 200, body: null,
          text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn_id: 'new-turn', turn: {
            turn_id: 'new-turn', user_message: 'Draft for new general chat', answer: 'New general answer',
            trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
          } })}\n\n`,
        } as Response
      }
      return baseImplementation(input, init)
    })
    const firstRender = render(<OpenAgronomyApp />)
    expect(await screen.findByText('Old general answer')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('reset-chat'))
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Draft for new general chat' } })
    firstRender.unmount()

    render(<OpenAgronomyApp />)
    expect(await screen.findByLabelText('Your question')).toHaveValue('Draft for new general chat')
    expect(screen.queryByText('Old general answer')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByText('New general answer')).toBeInTheDocument()
    const create = fetchMock.mock.calls.find(([url, init]) => String(url) === '/api/sessions' && init?.method === 'POST')
    const createdKey = JSON.parse(String(create?.[1]?.body || '{}')).context.field_conversation_key
    expect(createdKey).toMatch(/^general:chat:/)
  })

  it('restores an unsent draft when the selected saved field reloads', async () => {
    const field = {
      id: 'field-restored-draft', field_context_id: 'field-restored-draft', name: 'Draft field',
      crop: 'canola', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'point', point: { lat: 53.3, lon: -113.6 } }, regionalContext: '', geoPriors: null,
      sourceBoundary: 'Regional context is not field truth.', createdAt: '2026-07-20T12:00:00Z',
      storageMode: 'account_workspace',
    }
    installFetchMock({ ...emptyDemoFields, fields: [field] })
    const firstRender = render(<OpenAgronomyApp />)
    await selectActiveField('field-restored-draft')
    fireEvent.change(screen.getByLabelText('Your question'), {
      target: { value: 'Inspect the north edge before making a rate decision.' },
    })
    firstRender.unmount()

    render(<OpenAgronomyApp />)
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Active field' })).toHaveValue('field-restored-draft'))
    await waitFor(() => expect(screen.getByLabelText('Your question')).toHaveValue(
      'Inspect the north edge before making a rate decision.',
    ))
    expect(screen.getByRole('heading', { name: 'Questions · Draft field' })).toBeInTheDocument()
  })

  it('ignores the first StrictMode bootstrap when its session response arrives after the second', async () => {
    const current = { session_id: 'session-current', turns_included: true,
      context: { field_conversation_key: 'general' },
      turns: [{ turn_id: 'turn-current', user_message: 'Current question', answer: 'Current answer',
        trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }] }
    const stale = { session_id: 'session-stale', turns_included: true,
      context: { field_conversation_key: 'general' },
      turns: [{ turn_id: 'turn-stale', user_message: 'Stale question', answer: 'Stale answer',
        trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }] }
    const baseFetch = installFetchMock()
    const baseImplementation = baseFetch.getMockImplementation()!
    let releaseFirst!: (value: Response) => void
    const firstSessions = new Promise<Response>(resolve => { releaseFirst = resolve })
    let listingCount = 0
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/sessions?include_archived=true&include_turns=false') {
        listingCount += 1
        return listingCount === 1 ? firstSessions : jsonResponse([current])
      }
      return baseImplementation(input, init)
    })
    render(<StrictMode><OpenAgronomyApp /></StrictMode>)
    expect(await screen.findByText('Current answer')).toBeInTheDocument()
    await act(async () => {
      releaseFirst(jsonResponse([stale]))
      await firstSessions
    })
    expect(screen.getByText('Current answer')).toBeInTheDocument()
    expect(screen.queryByText('Stale answer')).not.toBeInTheDocument()
    expect(listingCount).toBe(2)
  })

  it('binds delayed bootstrap sessions to the field selected while the list was loading', async () => {
    const field = {
      id: 'field-during-bootstrap', field_context_id: 'field-during-bootstrap', name: 'Bootstrap field',
      crop: 'barley', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'point', point: { lat: 53.3, lon: -113.6 } }, regionalContext: '', geoPriors: null,
      sourceBoundary: 'Regional context is not field truth.', createdAt: '2026-07-20T12:00:00Z',
      storageMode: 'account_workspace',
    }
    const baseFetch = installFetchMock({ ...emptyDemoFields, fields: [field] })
    const baseImplementation = baseFetch.getMockImplementation()!
    let releaseSessions!: (value: Response) => void
    const pendingSessions = new Promise<Response>(resolve => { releaseSessions = resolve })
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input) === '/api/sessions?include_archived=true&include_turns=false'
        ? pendingSessions
        : baseImplementation(input, init))
    render(<OpenAgronomyApp />)
    await screen.findByRole('option', { name: 'Bootstrap field' })
    await selectActiveField(field.id)
    await act(async () => {
      releaseSessions(jsonResponse([
        { session_id: 'session-general', turns_included: true,
          context: { field_conversation_key: 'general' },
          turns: [{ turn_id: 'turn-general', user_message: 'General question', answer: 'General answer',
            trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }] },
        { session_id: 'session-field', turns_included: true,
          context: { field_context_id: field.id, field_conversation_key: `field:${field.id}` },
          turns: [{ turn_id: 'turn-field', user_message: 'Field question', answer: 'Selected field answer',
            trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } }] },
      ]))
      await pendingSessions
    })
    expect(await screen.findByText('Selected field answer')).toBeInTheDocument()
    expect(screen.queryByText('General answer')).not.toBeInTheDocument()
  })

  it('blocks Enter and direct form submission until the saved field identity is restored', async () => {
    const field = {
      id: 'field-chat-bootstrap', field_context_id: 'field-chat-bootstrap', name: 'Restored chat field',
      crop: 'barley', region: 'Leduc County', jurisdiction: 'Alberta', acres: '', concern: '', notes: '',
      geometry: { kind: 'point', point: { lat: 53.3, lon: -113.6 } }, regionalContext: '', geoPriors: null,
      sourceBoundary: 'Regional context is not field truth.', createdAt: '2026-07-20T12:00:00Z',
      storageMode: 'account_workspace',
    }
    window.localStorage.setItem('open-agronomy-agent.active-field.v1', field.id)
    const fetchMock = installFetchMock()
    const baseImplementation = fetchMock.getMockImplementation()!
    let releaseFields!: (value: Response) => void
    const pendingFields = new Promise<Response>(resolve => { releaseFields = resolve })
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input) === '/api/fields' && (!init?.method || init.method === 'GET')
        ? pendingFields : baseImplementation(input, init))
    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    const composer = screen.getByLabelText('Your question') as HTMLTextAreaElement
    fireEvent.change(composer, { target: { value: 'Question while the saved field is loading' } })
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    fireEvent.keyDown(composer, { key: 'Enter', code: 'Enter' })
    fireEvent.submit(composer.form!)
    await act(async () => { await Promise.resolve() })
    const sessionCreates = () => fetchMock.mock.calls.filter(([url, init]) => String(url) === '/api/sessions' && init?.method === 'POST')
    expect(sessionCreates()).toHaveLength(0)

    await act(async () => { releaseFields(jsonResponse({ ...emptyDemoFields, fields: [field] })); await pendingFields })
    await screen.findByRole('heading', { name: `Questions · ${field.name}` })
    fireEvent.change(composer, { target: { value: 'Question for the restored field' } })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
    fireEvent.keyDown(composer, { key: 'Enter', code: 'Enter' })
    await waitFor(() => expect(sessionCreates()).toHaveLength(1))
    const body = JSON.parse(String(sessionCreates()[0][1]?.body))
    expect(body.context).toMatchObject({ field_context_id: field.id, field_conversation_key: `field:${field.id}` })
  })

  it('keeps field creation closed until the initial field library response settles', async () => {
    const fetchMock = installFetchMock()
    const baseImplementation = fetchMock.getMockImplementation()!
    let releaseFields!: (value: Response) => void
    const pendingFields = new Promise<Response>(resolve => { releaseFields = resolve })
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input) === '/api/fields' && (!init?.method || init.method === 'GET')
        ? pendingFields
        : baseImplementation(input, init))
    render(<OpenAgronomyApp />)

    const addField = screen.getByRole('button', { name: 'Add field' })
    expect(addField).toBeDisabled()
    fireEvent.click(addField)
    expect(screen.queryByRole('dialog', { name: 'Add a field' })).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url, init]) => String(url) === '/api/fields' && init?.method === 'POST')).toBe(false)

    await act(async () => {
      releaseFields(jsonResponse(emptyDemoFields))
      await pendingFields
    })
    expect(addField).toBeEnabled()
  })

  it('keeps a newly created field when the first StrictMode field bootstrap resolves late', async () => {
    const fetchMock = installFetchMock()
    const baseImplementation = fetchMock.getMockImplementation()!
    let releaseFirst!: (value: Response) => void
    const firstFields = new Promise<Response>(resolve => { releaseFirst = resolve })
    let fieldGetCount = 0
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/fields' && (!init?.method || init.method === 'GET')) {
        fieldGetCount += 1
        return fieldGetCount === 1 ? firstFields : jsonResponse(emptyDemoFields)
      }
      return baseImplementation(input, init)
    })
    render(<StrictMode><OpenAgronomyApp /></StrictMode>)
    const addField = await screen.findByRole('button', { name: 'Add field' })
    await waitFor(() => expect(addField).toBeEnabled())
    fireEvent.click(addField)
    const setup = await screen.findByRole('dialog', { name: 'Add a field' })
    fireEvent.change(within(setup).getByLabelText('Field name'), { target: { value: 'StrictMode field' } })
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    fireEvent.click(await within(setup).findByRole('button', { name: 'Mock draw boundary' }))
    fireEvent.click(within(setup).getByRole('button', { name: 'Continue' }))
    fireEvent.click(within(setup).getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(new URLSearchParams(window.location.hash.split('?')[1]).get('field')).toBe('field-context-1'))
    expect(fetchMock.mock.calls.filter(([url, init]) => String(url) === '/api/fields' && init?.method === 'POST')).toHaveLength(1)

    await act(async () => {
      releaseFirst(jsonResponse(emptyDemoFields))
      await firstFields
    })
    openPrimaryPage('Map')
    expect(screen.getByRole('heading', { name: 'Questions · StrictMode field' })).toBeInTheDocument()
    expect(fieldGetCount).toBe(2)
  })
})

// Typed transport fixtures exercise the production UI; actual planning/execution
// parity is covered by tests/test_turn_readiness.py, not inferred by this mock.
const missingModelConfig = {
  ...bootConfig, models: ['missing-model'],
  model_profiles: [{ id: 'missing-model', label: 'Missing model', role: 'answer', max_tokens: 240, local_ready: false, local_detail: 'Model weights are not installed.' }],
}
const readinessResponse = (body: { request_id: string; session_id?: string | null; turn: { message: string; mode: string; session_context?: { field_context_id?: string } } }, status: TurnReadiness['status'] = 'ready'): TurnReadiness => ({
  schema_version: 'open_agronomy_agent.turn_readiness.v1', request_id: body.request_id,
  requires_model: status === 'model_required', status, readiness_binding: 'a'.repeat(64),
  binding: { message: body.turn.message, mode: body.turn.mode, session_id: body.session_id || null, field_context_id: body.turn.session_context?.field_context_id || null },
  calculator: status === 'model_required' ? null : { operation: 'unit_conversion', missing_inputs: status === 'clarification_required' ? ['tkw_g'] : [], requirements: {}, clarification: status === 'clarification_required' ? 'To calculate this, provide tkw_g.' : null },
  boundary: 'Supplied-input arithmetic or clarification; no recommendation authority.',
})

describe('production request-bound calculator Ask gate', () => {
  it.each(['ready', 'clarification_required'] as const)('submits %s without an installed model using the current server binding', async status => {
    const fetchMock = installFetchMock()
    const base = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/configs') return jsonResponse(missingModelConfig)
      if (url === '/api/turn-readiness') return jsonResponse(readinessResponse(JSON.parse(String(init?.body)), status))
      if (url === '/api/sessions' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        return jsonResponse({ session_id: 'session-calculator', context: body.context, turns: [] })
      }
      if (url === '/api/sessions/session-calculator/turns/stream') return {
        ok: true, status: 200, body: null,
        text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn_id: 'calculator-turn', turn: { ...publicityTurn(status === 'ready' ? 'tool' : 'clarification'), turn_id: 'calculator-turn', user_message: 'Exact calculator request', answer: 'Canonical calculator response' } })}\n\n`,
      } as Response
      return base(input, init)
    })
    render(<OpenAgronomyApp />)
    await screen.findByText('Model weights are not installed.')
    expect(screen.getByText('Model optional for calculations')).toBeInTheDocument()
    expect(screen.getByText('Enter a question to check local calculation support, or install a model for generated answers.')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Exact calculator request' } })
    const ask = screen.getByRole('button', { name: 'Ask' })
    await waitFor(() => expect(ask).toBeEnabled())
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/sessions')).toHaveLength(0)
    fireEvent.click(ask)
    expect(await screen.findByText('Canonical calculator response')).toBeInTheDocument()
    expect(screen.getByLabelText('Answer execution and origin')).toHaveTextContent(`${status === 'ready' ? 'Local tool result' : 'Local tool clarification'} · Model not used`)
    expect(screen.getByLabelText('Your question')).toHaveValue('')
    expect(screen.getByText('Next question readiness')).toBeInTheDocument()
    expect(screen.getByText('Model optional for calculations')).toBeInTheDocument()
    const submission = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/turns/stream'))
    const payload = JSON.parse(String(submission?.[1]?.body))
    expect(payload.readiness_binding).toBe('a'.repeat(64))
    expect(payload.message).toBe('Exact calculator request')
    expect(payload.model_id).toBe('missing-model')
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/turn-readiness').length).toBeGreaterThanOrEqual(2)
  })

  it('ignores a delayed old-question preview and leaves ordinary generation gated', async () => {
    const fetchMock = installFetchMock()
    const base = fetchMock.getMockImplementation()!
    let resolveOld: ((value: Response) => void) | undefined
    let oldBody: Parameters<typeof readinessResponse>[0] | undefined
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/configs') return jsonResponse(missingModelConfig)
      if (String(input) === '/api/turn-readiness') {
        const body = JSON.parse(String(init?.body))
        if (body.turn.message === 'Old exact question') {
          oldBody = body
          return new Promise<Response>(resolve => { resolveOld = resolve })
        }
        return jsonResponse(readinessResponse(body, 'model_required'))
      }
      return base(input, init)
    })
    render(<OpenAgronomyApp />)
    await screen.findByText('Model weights are not installed.')
    const question = screen.getByLabelText('Your question')
    fireEvent.change(question, { target: { value: 'Old exact question' } })
    await waitFor(() => expect(resolveOld).toBeDefined())
    expect(screen.getByText('Checking calculation support')).toBeInTheDocument()
    expect(screen.queryByText('Model setup required')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    fireEvent.change(question, { target: { value: 'Why are wheat leaves yellow?' } })
    await act(async () => resolveOld!(jsonResponse(readinessResponse(oldBody!))))
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    expect(question).toHaveValue('Why are wheat leaves yellow?')
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/turn-readiness')).toHaveLength(2))
    expect(await screen.findByText('Model setup required')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/turns/stream'))).toBe(false)
  })

  it('retains the draft when final server readiness fails and never dispatches the turn', async () => {
    const fetchMock = installFetchMock()
    const base = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/configs') return jsonResponse(missingModelConfig)
      if (url === '/api/turn-readiness') {
        const body = JSON.parse(String(init?.body))
        if (body.session_id) throw new Error('Controlled readiness transport failure')
        return jsonResponse(readinessResponse(body))
      }
      if (url === '/api/sessions' && init?.method === 'POST') return jsonResponse({ session_id: 'session-preflight-failure', context: JSON.parse(String(init.body)).context, turns: [] })
      return base(input, init)
    })
    render(<OpenAgronomyApp />)
    await screen.findByText('Model weights are not installed.')
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Retained exact draft' } })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByText(/Controlled readiness transport failure/)).toBeInTheDocument()
    expect(screen.getByLabelText('Your question')).toHaveValue('Retained exact draft')
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/turns/stream'))).toBe(false)
  })
})


it('eight canceled final preflights do not consume operation recovery slots or block the next real dispatch', async () => {
  const fetchMock = installFetchMock()
  const base = fetchMock.getMockImplementation()!
  let cancelFinal = true
  let sessionNumber = 0
  const pending: Array<{ body: Parameters<typeof readinessResponse>[0]; resolve: (value: Response) => void }> = []
  fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/configs') return jsonResponse(missingModelConfig)
    if (url === '/api/turn-readiness') {
      const body = JSON.parse(String(init?.body))
      if (body.session_id && cancelFinal) return new Promise<Response>(resolve => pending.push({ body, resolve }))
      return jsonResponse(readinessResponse(body))
    }
    if (url === '/api/sessions' && init?.method === 'POST') {
      const body = JSON.parse(String(init.body))
      return jsonResponse({ session_id: `session-cancel-${++sessionNumber}`, context: body.context, turns: [] })
    }
    if (url.endsWith('/turns/stream')) return {
      ok: true, status: 200, body: null,
      text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn_id: 'actually-dispatched', turn: { turn_id: 'actually-dispatched', answer: 'Ninth request completed', trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } } })}\n\n`,
    } as Response
    return base(input, init)
  })
  render(<OpenAgronomyApp />)
  await screen.findByText('Model weights are not installed.')
  for (let index = 0; index < 8; index += 1) {
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: `Canceled exact request ${index}` } })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
    const before = pending.length
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(pending.length).toBeGreaterThan(before))
    fireEvent.click(screen.getByTestId('reset-chat'))
    await act(async () => { for (const item of pending.splice(0)) item.resolve(jsonResponse(readinessResponse(item.body))) })
  }
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/turns/stream'))).toBe(false)
  cancelFinal = false
  fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Ninth real request' } })
  await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
  expect(await screen.findByText('Ninth request completed')).toBeInTheDocument()
  expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/turns/stream'))).toHaveLength(1)
  expect(screen.queryByText(/Eight earlier requests/)).not.toBeInTheDocument()
})

it.each(['ready', 'unknown'] as const)('uses the server tank-coverage disposition %s without a client operand heuristic', async status => {
  const questionText = 'Calculate how much area will a 1000 L sprayer tank cover applying 100 L/ha, ignoring unusable tank volume?'
  const fetchMock = installFetchMock()
  const base = fetchMock.getMockImplementation()!
  fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/configs') return jsonResponse(missingModelConfig)
    if (url === '/api/turn-readiness') {
      const body = JSON.parse(String(init?.body))
      const response = readinessResponse(body)
      response.status = status
      response.requires_model = status === 'ready' ? false : null
      response.calculator = { operation: 'tank_coverage', missing_inputs: [], requirements: { required: ['tank_volume_l', 'application_volume_l_per_ha'] } }
      return jsonResponse(response)
    }
    if (url === '/api/sessions' && init?.method === 'POST') return jsonResponse({ session_id: 'session-tank', context: JSON.parse(String(init.body)).context, turns: [] })
    if (url === '/api/sessions/session-tank/turns/stream') return {
      ok: true, status: 200, body: null,
      text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn_id: 'tank-turn', turn: { turn_id: 'tank-turn', user_message: questionText, answer: '10 ha. Calculation from supplied tank inputs.', trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] } } })}\n\n`,
    } as Response
    return base(input, init)
  })
  render(<OpenAgronomyApp />)
  await screen.findByText('Model weights are not installed.')
  fireEvent.change(screen.getByLabelText('Your question'), { target: { value: questionText } })
  await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url) === '/api/turn-readiness')).toBe(true))
  const ask = screen.getByRole('button', { name: 'Ask' })
  if (status === 'unknown') {
    expect(await screen.findByText(/complete-input readiness has not been verified/)).toBeInTheDocument()
    expect(ask).toBeDisabled()
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/turns/stream'))).toBe(false)
  } else {
    await waitFor(() => expect(ask).toBeEnabled())
    fireEvent.click(ask)
    expect(await screen.findByText('10 ha. Calculation from supplied tank inputs.')).toBeInTheDocument()
    const submitted = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/turns/stream'))
    const payload = JSON.parse(String(submitted?.[1]?.body))
    expect(payload.message).toBe(questionText)
    expect(payload.readiness_binding).toBe('a'.repeat(64))
  }
})

type PublicityOriginKind = 'model' | 'tool' | 'clarification' | 'rewrite' | 'conservative' | 'legacy' | 'conflicting' | 'failed' | 'skipped' | 'unverified'
const publicityTurn = (kind: PublicityOriginKind): Turn => {
  const tool = kind === 'tool' || kind === 'clarification'
  const path = tool ? kind === 'tool' ? 'deterministic_tool_result' : 'deterministic_tool_clarification' : 'model_generation'
  const rewrite = kind === 'rewrite', conservative = kind === 'conservative', failed = kind === 'failed'
  const origin = {
    origin_class: tool ? 'deterministic_bypass' : rewrite ? 'verifier_editor_rewrite' : conservative ? 'verifier_conservative_fallback' : failed ? 'analysis_unavailable_fallback' : 'configured_model',
    generation_path: path, draft_sha256: 'c'.repeat(64), post_verification_sha256: (rewrite || conservative ? 'd' : 'c').repeat(64), final_sha256: 'e'.repeat(64),
    fallback_used: conservative || failed, fallback_kind: conservative ? 'verification_conservative' : failed ? 'generation_unavailable' : null,
    rewrite_accepted: rewrite, verification_fallback_applied: conservative, replacement_used: rewrite || conservative,
    verification_action: rewrite ? 'accepted_editor_rewrite' : conservative ? 'conservative_fallback' : tool ? 'typed_capability_validation' : 'not_triggered',
    verification_receipt_sha256: 'f'.repeat(64),
  }
  const stage = (stage_id: string, position: number, state: string, evidence: Record<string, unknown>): TurnExecutionStageReceipt => ({
    schema_version: 'open_agronomy_agent.execution_stage_receipt.v2', topology_version: 'open_agronomy_agent.production_stage_topology.v3',
    stage_id, position, state, evidence, evidence_sha256: 'a'.repeat(64), receipt_sha256: 'b'.repeat(64),
  })
  const turn: Turn = {
    turn_id: `publicity-${kind}`, user_message: `Publicity ${kind} question`, answer: `Publicity ${kind} answer`, answer_status: 'draft',
    system_state: { mode: 'agronomic_rag', model_id: 'retained-configured-model', rag_config: null, prompt_version: 'fixture', generation_path: path,
      model_identity: { status: kind === 'unverified' ? 'unverified_optional' : 'verified_runtime_receipt', configured_model_id: 'retained-configured-model', response_model_id: 'retained-response-model' } },
    trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [], metadata: { generation_path: path, execution_stage_receipts: [
      stage('deterministic_bypass', 10, tool ? 'executed' : 'not_applicable', { bypass_selected: tool, generation_path: path }),
      stage('draft_generation', 11, tool ? 'bypassed' : failed ? 'failed' : kind === 'skipped' ? 'disabled_by_arm' : 'executed', { generation_path: path, model_call_executed: !tool && !failed && kind !== 'skipped', draft_sha256: origin.draft_sha256 }),
      stage('verification', 12, rewrite || conservative ? 'executed' : 'not_applicable', {
        executed: rewrite || conservative, adjudication_sha256: origin.verification_receipt_sha256,
        draft_sha256: origin.draft_sha256, post_verification_sha256: origin.post_verification_sha256,
      }),
      stage('fallback_origin', 16, 'executed', { ...origin, origin_record: origin }),
    ] } },
  }
  if (kind === 'legacy') delete turn.trace!.metadata!.execution_stage_receipts
  if (kind === 'conflicting') turn.system_state!.generation_path = 'contradictory-path'
  return turn
}
const installPublicitySavedTurn = (turn: Turn) => {
  const fetchMock = installFetchMock(emptyDemoFields, uploadPayload, [{ session_id: 'publicity-session', turns_included: true, context: { field_conversation_key: 'general' }, turns: [turn] }])
  const base = fetchMock.getMockImplementation()!
  fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => String(input) === '/api/configs' ? jsonResponse(missingModelConfig) : base(input, init))
  return fetchMock
}

describe('production answer origin and publicity wording', () => {
  it.each([
    ['model', 'Configured model response · Model call recorded'],
    ['tool', 'Local tool result · Model not used'],
    ['rewrite', 'Verifier rewrite · Model call recorded'],
    ['conservative', 'Verifier conservative fallback · Model call recorded'],
    ['legacy', 'Final origin not recorded · Execution not recorded'],
    ['conflicting', 'Final origin unavailable · Execution evidence conflicts'],
    ['failed', 'Analysis unavailable fallback · Model call not executed · generation unavailable'],
    ['skipped', 'Final origin unavailable · Model call not executed · generation skipped'],
    ['unverified', 'Final origin unavailable · Model call recorded'],
  ] as Array<[PublicityOriginKind, string]>)('reopens %s with its own origin while the selected model is unavailable', async (kind, label) => {
    const turn = publicityTurn(kind), before = JSON.stringify(turn)
    installPublicitySavedTurn(turn)
    render(<OpenAgronomyApp />)
    await screen.findByText(turn.answer)
    expect(screen.getByLabelText('Answer execution and origin')).toHaveTextContent(label)
    expect(screen.getByText('Model optional for calculations')).toBeInTheDocument()
    expect(screen.getByText('Next question readiness')).toBeInTheDocument()
    expect(JSON.stringify(turn)).toBe(before)
  })

  it('keeps setup notices and final-origin claims out of pending answers', async () => {
    const fetchMock = installFetchMock(), base = fetchMock.getMockImplementation()!
    let release!: (value: Response) => void
    const pending = new Promise<Response>(resolve => { release = resolve })
    const completed = publicityTurn('tool')
    let streamRequested = false
    let backgroundReadinessReturned = false
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/configs') return jsonResponse(missingModelConfig)
      if (url === '/api/turn-readiness') {
        const body = JSON.parse(String(init?.body))
        if (streamRequested) {
          backgroundReadinessReturned = true
          return jsonResponse(readinessResponse(body, 'model_required'))
        }
        return jsonResponse(readinessResponse(body))
      }
      if (url === '/api/sessions' && init?.method === 'POST') return jsonResponse({ session_id: 'pending-origin', context: JSON.parse(String(init.body)).context, turns: [] })
      if (url === '/api/sessions/pending-origin/turns/stream') {
        streamRequested = true
        return pending
      }
      return base(input, init)
    })
    render(<OpenAgronomyApp />)
    await screen.findByText('Model weights are not installed.')
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: completed.user_message } })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(await screen.findByLabelText('Answer execution and origin')).toHaveTextContent('Preparing answer…')
    await waitFor(() => expect(backgroundReadinessReturned).toBe(true))
    expect(screen.queryByText(/^(Model setup required|Calculation ready|Calculation input needed|Checking calculation support|Model optional for calculations)$/)).not.toBeInTheDocument()
    await act(async () => { release({ ok: true, status: 200, body: null, text: async () => `event: answer.completed\ndata: ${JSON.stringify({ turn: completed })}\n\n` } as Response) })
    await screen.findByText(completed.answer)
    expect(screen.getByLabelText('Answer execution and origin')).toHaveTextContent('Local tool result · Model not used')
    expect(screen.getByText('Model optional for calculations')).toBeInTheDocument()
  })

  it.each(['missing', 'failed', 'disabled_by_arm'])('does not expose verifier final labels with %s verification', async state => {
    for (const kind of ['rewrite', 'conservative'] as const) {
      const turn = publicityTurn(kind)
      const receipts = turn.trace!.metadata!.execution_stage_receipts!
      if (state === 'missing') turn.trace!.metadata!.execution_stage_receipts = receipts.filter(stage => stage.stage_id !== 'verification')
      else receipts.find(stage => stage.stage_id === 'verification')!.state = state
      installPublicitySavedTurn(turn)
      const rendered = render(<OpenAgronomyApp />)
      await screen.findByText(turn.answer)
      const origin = screen.getByLabelText('Answer execution and origin')
      expect(origin).toHaveTextContent('Final origin unavailable')
      expect(origin).not.toHaveTextContent(/Verifier rewrite|Verifier conservative fallback/)
      rendered.unmount()
    }
  })

  it('shows retained soil evidence in an offline answer with no live adapter result', async () => {
    const turn = publicityTurn('tool')
    turn.trace!.metadata!.field_context_compiler = {
      status: 'available',
      live_context: [],
      retained_context: [{
        adapter: 'nrcs-soil-survey-geometry',
        label: 'USDA NRCS Soil Data Access',
        facts: ['Mapped soil unit: Synthetic loam complex'],
        fetched_at: '2026-11-22T20:00:00+00:00',
        snapshot_id: 'retained-nrcs',
      }],
    }
    installPublicitySavedTurn(turn)
    render(<OpenAgronomyApp />)
    await screen.findByText(turn.answer)
    expect(screen.getByText('Context used').closest('summary')).toHaveTextContent('USDA NRCS Soil Data Access')
    fireEvent.click(screen.getByRole('button', { name: /Sources & checks/ }))
    const context = within(screen.getByRole('dialog', { name: 'Sources & checks' }))
    fireEvent.click((await context.findByText('Compiled field context')).closest('summary')!)
    expect(context.getByText('USDA NRCS Soil Data Access')).toBeVisible()
    expect(context.getByText('Mapped soil unit: Synthetic loam complex')).toBeVisible()
    expect(context.getByText('Retained public check · Fetched 2026-11-22')).toBeVisible()
  })

  it('keeps retrieval separate from coverage IDs, consumption and current authority', async () => {
    const turn = publicityTurn('tool')
    turn.trace!.retrieved_docs = [{ rank: 1, doc_id: 'retrieved-context', title: 'Dated regional context', source_type: 'context', score: 1 }]
    turn.knowledge_coverage = { capture_status: 'captured', boundaries: [{ jurisdiction: 'Alberta', status: 'province_specific_guidance_retrieved', retrieved_source_ids: [], retrieved_context_source_ids: [] }] }
    installPublicitySavedTurn(turn)
    render(<OpenAgronomyApp />)
    await screen.findByText(turn.answer)
    fireEvent.click(screen.getByRole('button', { name: /Sources & checks/ }))
    expect(screen.getAllByText('1 retrieved').length).toBeGreaterThan(0)
    expect(screen.getByText('Provincial guidance retrieved')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Technical receipt', { selector: 'summary' }))
    expect(screen.getByText(/No source IDs recorded in this answer’s coverage receipt/)).toBeInTheDocument()
    expect(screen.queryByText('No local source retrieved')).not.toBeInTheDocument()
    expect(screen.queryByText('Applied guidance used')).not.toBeInTheDocument()
    expect(screen.queryByText('1 used')).not.toBeInTheDocument()
  })

  it('preserves final fallback lineage in the inline Sources & checks dialog without mutating the turn', async () => {
    const turn = publicityTurn('conservative'), before = JSON.stringify(turn)
    installPublicitySavedTurn(turn)
    render(<OpenAgronomyApp />)
    await screen.findByText(turn.answer)
    fireEvent.click(screen.getByRole('button', { name: /Sources & checks/ }))
    const dialog = within(screen.getByRole('dialog', { name: 'Sources & checks' }))
    fireEvent.click(dialog.getByText('Technical receipt', { selector: 'summary' }))
    expect(dialog.getByText(/Verifier conservative fallback · Model call recorded/)).toBeVisible()
    expect(dialog.queryByText(/Configured model response/)).not.toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: 'Copy review report' })).not.toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: 'Download .md' })).not.toBeInTheDocument()
    expect(JSON.stringify(turn)).toBe(before)
  })
})


it.each(['general', 'example'])('clears a saved season when changing to %s question scope', async (scope) => {
  const field = { id: 'season-field', field_context_id: 'season-field', name: 'Season field',
    crop: '', region: '', jurisdiction: '', concern: '', notes: '', acres: '',
    geometry: { kind: 'none' }, createdAt: '2026-11-05', storageMode: 'account_workspace' }
  const session = { session_id: 'season-chat', title: 'Season question', turns: [], turns_included: true,
    context: { field_context_id: field.id, field_conversation_key: `field:${field.id}`, field_season: 2026 } }
  window.localStorage.setItem('open-agronomy-agent.active-field.v1', field.id)
  const fetchMock = installFetchMock({ ...emptyDemoFields, fields: [field] }, uploadPayload, [session])
  const base = fetchMock.getMockImplementation()!
  fetchMock.mockImplementation(async (input, init) => String(input) === '/api/sessions/season-chat'
    ? jsonResponse(session) : base(input, init))
  render(<OpenAgronomyApp />)
  const conversations = await screen.findByRole('combobox', { name: 'Saved conversations' })
  await waitFor(() => expect(within(conversations).getByRole('option', { name: 'Season question' })).toBeInTheDocument())
  expect(await screen.findByText('2026 season', { selector: '.question-season' })).toBeVisible()
  fireEvent.change(conversations, { target: { value: 'season-chat' } })
  const question = screen.getByLabelText('Your question')
  fireEvent.change(question, { target: { value: 'Saved season question' } })
  const requests = () => fetchMock.mock.calls.filter(([url]) => String(url) === '/api/turn-readiness')
    .map(([, init]) => JSON.parse(String(init?.body)).turn)
  await waitFor(() => expect(requests().some(turn => turn.session_context.field_season === 2026)).toBe(true))
  fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: '' } })
  if (scope === 'example') fireEvent.click(screen.getByRole('button', { name: /Explore an example field/i }))
  fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'New scope question' } })
  await waitFor(() => expect(requests().some(turn => turn.message === 'New scope question')).toBe(true))
  const next = requests().find(turn => turn.message === 'New scope question')
  expect(next.session_context.field_season).toBeUndefined()
  expect(next.session_context.field_context.field_season).toBeUndefined()
})

describe('Round 3 Questions declutter, rename/archive, acreage parity, and calculation sources', () => {
  it('cleans raw soil survey IDs from saved chat titles and supports renaming and archiving via PATCH', async () => {
    const initialSession = {
      session_id: 'sess-clean-1',
      title: 'AAFC Alberta Detailed Soil Survey AB_SOIL_ABD192014356',
      status: 'active',
      archived: false,
      turns: [],
      turns_included: true,
      context: { field_conversation_key: 'general' },
    }
    let currentTitle = initialSession.title
    let isArchived = false
    const base = installFetchMock(emptyDemoFields, uploadPayload, [initialSession])
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/sess-clean-1' && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body))
        if (typeof body.title === 'string') currentTitle = body.title
        if (body.archived === true) isArchived = true
        return jsonResponse({ ...initialSession, title: currentTitle, archived: isArchived, status: isArchived ? 'archived' : 'active' })
      }
      return base(input, init)
    })
    vi.stubGlobal('fetch', fetchMock)
    window.location.hash = '#analyze'

    render(<OpenAgronomyApp />)
    const select = await screen.findByRole('combobox', { name: 'Saved conversations' })
    await waitFor(() => expect(within(select).getByRole('option', { name: 'General chat' })).toBeInTheDocument())
    expect(screen.queryByText(/AB_SOIL_ABD192014356/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Rename conversation' }))
    const titleInput = screen.getByLabelText('Conversation title')
    fireEvent.change(titleInput, { target: { value: 'Spring fertility plan' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(within(screen.getByRole('combobox', { name: 'Saved conversations' })).getByRole('option', { name: 'Spring fertility plan' })).toBeInTheDocument())
    expect(fetchMock).toHaveBeenCalledWith('/api/sessions/sess-clean-1', expect.objectContaining({
      method: 'PATCH',
      body: JSON.stringify({ title: 'Spring fertility plan' }),
    }))

    fireEvent.click(screen.getByRole('button', { name: 'Archive conversation' }))
    fireEvent.click(screen.getByRole('button', { name: 'Archive' }))

    await waitFor(() => expect(within(screen.getByRole('combobox', { name: 'Saved conversations' })).queryByRole('option', { name: 'Spring fertility plan' })).not.toBeInTheDocument())
    expect(fetchMock).toHaveBeenCalledWith('/api/sessions/sess-clean-1', expect.objectContaining({
      method: 'PATCH',
      body: JSON.stringify({ archived: true, status: 'archived' }),
    }))
  })

  it('uses geodesic boundary area in Questions and resets cleanly to General overview', async () => {
    const geodesicField = {
      id: 'geo-parity-field',
      field_context_id: 'geo-parity-field',
      name: 'Quarter Section 155',
      crop: 'barley',
      region: 'Leduc County',
      jurisdiction: 'Alberta',
      concern: '',
      notes: '',
      acres: '155',
      boundary_area_m2: 627667.43,
      geometry: {
        kind: 'polygon' as const,
        points: [
          { lat: 53.296, lon: -113.608 },
          { lat: 53.296, lon: -113.592 },
          { lat: 53.304, lon: -113.592 },
          { lat: 53.304, lon: -113.608 },
        ],
        acres: 155.1,
      },
      createdAt: '2026-11-05',
      storageMode: 'account_workspace',
    }
    window.localStorage.setItem('open-agronomy-agent.active-field.v1', geodesicField.id)
    window.location.hash = '#analyze'
    installFetchMock({ ...emptyDemoFields, fields: [geodesicField] })

    render(<OpenAgronomyApp />)
    fireEvent.click(await screen.findByRole('button', { name: 'Map' }))
    expect(await screen.findByText(/155\.1 ac · boundary estimate/)).toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: '' } })
    expect(await screen.findByText('No location selected')).toBeInTheDocument()
  })

  it('shows Local calculation in Sources & checks for deterministic calculator turns without zero-count noise', async () => {
    const turn = publicityTurn('tool')
    turn.trace!.route = { question_type: 'conceptual', risk_level: 'low' }
    turn.trace!.retrieved_docs = []
    turn.trace!.graph_hits = []
    turn.trace!.tool_invocations = [
      {
        schema_version: 'open_agronomy_agent.tool_result.v1',
        tool_id: 'agronomic_calculator',
        operation: 'unit_conversion',
        status: 'calculated',
        authority_role: 'supplied_inputs_arithmetic_only',
        payload: { kind: 'unit_conversion', status: 'calculated', value: 112.1, unit: 'kg/ha' },
      },
    ]
    installPublicitySavedTurn(turn)
    render(<OpenAgronomyApp />)
    await screen.findByText(turn.answer)
    fireEvent.click(screen.getByRole('button', { name: /Sources & checks/ }))
    const dialog = within(screen.getByRole('dialog', { name: 'Sources & checks' }))
    expect(dialog.getAllByText('Local calculation').length).toBeGreaterThan(0)
    expect(dialog.queryByText('Conceptual')).not.toBeInTheDocument()
    expect(dialog.queryByText(/not checked/i)).not.toBeInTheDocument()
    expect(dialog.queryByText('0 retrieved')).not.toBeInTheDocument()
    expect(dialog.queryByText('0 linked')).not.toBeInTheDocument()
  })
})

describe('Round 4 Questions UX fixes (map subtitle, 6-doc display, guard parity, max_tokens fallback)', () => {
  it('replaces the placeholder map subtitle when a field without region or jurisdiction is selected', async () => {
    const boundaryField = {
      id: 'test-field-1',
      field_context_id: 'test-field-1',
      name: 'test field',
      crop: '',
      region: '',
      jurisdiction: '',
      concern: '',
      notes: '',
      acres: '',
      boundary_area_m2: 627667.43,
      geometry: {
        kind: 'polygon' as const,
        points: [
          { lat: 53.296, lon: -113.608 },
          { lat: 53.296, lon: -113.592 },
          { lat: 53.304, lon: -113.592 },
          { lat: 53.304, lon: -113.608 },
        ],
        acres: 155.1,
      },
      createdAt: '2026-11-29',
      storageMode: 'account_workspace',
    }
    const pointOnlyField = {
      id: 'test-point-field',
      field_context_id: 'test-point-field',
      name: 'point only field',
      crop: '',
      region: '',
      jurisdiction: '',
      concern: '',
      notes: '',
      acres: '',
      geometry: { kind: 'point' as const, point: { lat: 53.3, lon: -113.6 } },
      createdAt: '2026-11-29',
      storageMode: 'account_workspace',
    }
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })))
    window.location.hash = '#analyze'
    installFetchMock({ ...emptyDemoFields, fields: [boundaryField, pointOnlyField] })

    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    const mapToolbar = document.querySelector('.map-toolbar') as HTMLElement
    expect(within(mapToolbar).getByText('Field map')).toBeInTheDocument()
    expect(within(mapToolbar).getByText('Select a field to focus the map.')).toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: boundaryField.id } })
    await waitFor(() => expect(within(mapToolbar).getByText('test field')).toBeInTheDocument())
    expect(within(mapToolbar).getByText('155.1 ac')).toBeInTheDocument()
    expect(within(mapToolbar).queryByText('Select a field to focus the map.')).not.toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: pointOnlyField.id } })
    await waitFor(() => expect(within(mapToolbar).getByText('point only field')).toBeInTheDocument())
    expect(within(mapToolbar).queryByText('Select a field to focus the map.')).not.toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox', { name: 'Active field' }), { target: { value: '' } })
    await waitFor(() => expect(within(mapToolbar).getByText('Select a field to focus the map.')).toBeInTheDocument())
  })

  it('renders all 6 retrieved documents and strictly matches guard check count to rendered cards without contradictory Evidence checks labels', async () => {
    const turn = publicityTurn('model')
    turn.trace!.retrieved_docs = Array.from({ length: 6 }, (_, index) => ({
      rank: index + 1,
      doc_id: `salinity-doc-${index + 1}`,
      title: `Salinity guidance document ${index + 1}`,
      snippet: `Excerpt ${index + 1} for salinity diagnostics.`,
      source_type: 'applied_guidance',
      score: 1 - index * 0.05,
    }))
    turn.trace!.tool_invocations = [
      { name: 'fertility_guard', payload: { boundary: 'Confirm soil-test values before selecting a rate.' } },
      { name: 'label_guard', payload: { boundary: 'Verify exact product label instructions.' } },
      { name: 'weather_guard', payload: { boundary: 'Check wind and rain timing before application.' } },
      { name: 'field_data_guard', payload: { boundary: 'Compare normal and affected field zones.' } },
    ]
    turn.trace!.metadata = {
      ...turn.trace!.metadata,
      tool_notes: ['fertility_guard', 'label_guard'],
    }
    installPublicitySavedTurn(turn)
    render(<OpenAgronomyApp />)
    await screen.findByText(turn.answer)

    fireEvent.click(screen.getByRole('button', { name: /Sources & checks/ }))
    const dialog = within(screen.getByRole('dialog', { name: 'Sources & checks' }))

    expect(dialog.queryByText(/not checked/i)).not.toBeInTheDocument()
    expect(dialog.queryByText(/1 active/i)).not.toBeInTheDocument()
    expect(dialog.getByText('4 guard checks · No external checks needed')).toBeInTheDocument()

    const evidenceDisclosure = dialog.getByText('Evidence checks').closest('details') as HTMLDetailsElement
    fireEvent.click(evidenceDisclosure.querySelector('summary')!)
    expect(within(evidenceDisclosure).getByText('Guard checks')).toBeInTheDocument()
    expect(within(evidenceDisclosure).getByText('4 applied')).toBeInTheDocument()
    const guardCard = within(evidenceDisclosure).getByText('Guard checks').closest('article') as HTMLElement
    expect(guardCard.querySelectorAll('li')).toHaveLength(4)
    expect(within(guardCard).getByText('Fertility decision guard')).toBeInTheDocument()
    expect(within(guardCard).getByText('Product label boundary guard')).toBeInTheDocument()
    expect(within(guardCard).getByText('Weather and drift guard')).toBeInTheDocument()
    expect(within(guardCard).getByText('Field-data quality guard')).toBeInTheDocument()

    const retrievedDisclosure = dialog.getAllByText('Retrieved context')
      .map((node) => node.closest('details'))
      .find((node): node is HTMLDetailsElement => node instanceof HTMLDetailsElement)!
    fireEvent.click(retrievedDisclosure.querySelector('summary')!)
    expect(within(retrievedDisclosure).queryByText(/Showing 4 of 6/i)).not.toBeInTheDocument()
    for (let index = 1; index <= 6; index += 1) {
      expect(within(retrievedDisclosure).getByText(`Salinity guidance document ${index}`)).toBeInTheDocument()
    }
  })

  it('defaults max_tokens to 640 when a model profile omits max_tokens', async () => {
    const profileWithoutMaxTokens = {
      ...bootConfig,
      models: ['gemma-4-e2b-it'],
      model_profiles: [{ id: 'gemma-4-e2b-it', label: 'Gemma', role: 'answer', local_ready: true }],
    }
    const base = installFetchMock()
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/configs') return jsonResponse(profileWithoutMaxTokens)
      return base(input, init)
    })
    vi.stubGlobal('fetch', fetchMock)
    window.location.hash = '#analyze'

    render(<OpenAgronomyApp />)
    await screen.findByText('Connected')
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'What causes soil salinity patches?' } })

    await waitFor(() => {
      const readinessCall = fetchMock.mock.calls.find(([url]) => String(url) === '/api/turn-readiness')
      expect(readinessCall).toBeDefined()
      const payload = JSON.parse(String(readinessCall?.[1]?.body))
      expect(payload.turn.max_tokens).toBe(640)
    })
  })

  it('accumulates live generation.token chunks before answer.completed and renders once on completion', async () => {
    const session = {
      session_id: 'session-live-stream',
      turns_included: true,
      context: { field_conversation_key: 'general' },
      turns: [],
    }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [session])
    const baseImplementation = baseFetch.getMockImplementation()!
    let controller!: ReadableStreamDefaultController<Uint8Array>
    const stream = new ReadableStream<Uint8Array>({ start(value) { controller = value } })
    const encode = (event: string, payload: unknown) =>
      new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/session-live-stream/turns/stream' && init?.method === 'POST') {
        return { ok: true, status: 200, body: stream, text: async () => '' } as Response
      }
      return baseImplementation(input, init)
    })

    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Explain soil pH.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() =>
      expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-live-stream/turns/stream')).toBe(true),
    )

    await act(async () => {
      controller.enqueue(encode('progress.step', {
        label: 'Generating answer locally (1 tokens · 42.0 tok/s)',
        progress: 78,
        elapsed_ms: 250,
        stage_id: 'model.decode_stream',
        tokens_generated: 1,
        tokens_per_second: 42.0,
      }))
      controller.enqueue(encode('generation.token', { token: 'Soil pH measures ' }))
    })
    expect(screen.getByText('Soil pH measures')).toBeInTheDocument()

    await act(async () => {
      controller.enqueue(encode('generation.token', { token: 'soil acidity and alkalinity.' }))
    })
    expect(screen.getByText('Soil pH measures soil acidity and alkalinity.')).toBeInTheDocument()

    const requestBody = JSON.parse(String(baseFetch.mock.calls.find(([url]) =>
      String(url) === '/api/sessions/session-live-stream/turns/stream')?.[1]?.body || '{}'))
    const completedTurn = {
      turn_id: 'turn-live-exact',
      session_id: 'session-live-stream',
      user_message: 'Explain soil pH.',
      answer: 'Soil pH measures soil acidity and alkalinity.',
      metadata: { client_operation_id: requestBody.client_operation_id },
      trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
    }
    await act(async () => {
      controller.enqueue(encode('answer.completed', { turn_id: completedTurn.turn_id, turn: completedTurn }))
      controller.close()
    })

    await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeInTheDocument())
    expect(screen.getAllByText('Soil pH measures soil acidity and alkalinity.')).toHaveLength(1)
  })

  it('replaces streamed draft text with authoritative verified text on answer.replaced and answer.completed', async () => {
    const session = {
      session_id: 'session-live-replace',
      turns_included: true,
      context: { field_conversation_key: 'general' },
      turns: [],
    }
    const baseFetch = installFetchMock(emptyDemoFields, uploadPayload, [session])
    const baseImplementation = baseFetch.getMockImplementation()!
    let controller!: ReadableStreamDefaultController<Uint8Array>
    const stream = new ReadableStream<Uint8Array>({ start(value) { controller = value } })
    const encode = (event: string, payload: unknown) =>
      new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)
    baseFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/sessions/session-live-replace/turns/stream' && init?.method === 'POST') {
        return { ok: true, status: 200, body: stream, text: async () => '' } as Response
      }
      return baseImplementation(input, init)
    })

    render(<OpenAgronomyApp />)
    expect(await screen.findByText('Connected')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your question'), { target: { value: 'Explain crop rotation.' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() =>
      expect(baseFetch.mock.calls.some(([url]) => String(url) === '/api/sessions/session-live-replace/turns/stream')).toBe(true),
    )

    await act(async () => {
      controller.enqueue(encode('generation.token', { token: 'Unverified draft text ' }))
      controller.enqueue(encode('generation.token', { token: 'with extra claims.' }))
    })
    expect(screen.getByText('Unverified draft text with extra claims.')).toBeInTheDocument()

    await act(async () => {
      controller.enqueue(encode('answer.replaced', {
        answer: 'Verified crop rotation guidance.',
        turn_id: 'turn-live-replaced',
      }))
    })
    expect(screen.queryByText(/Unverified draft text/)).not.toBeInTheDocument()
    expect(screen.getByText('Verified crop rotation guidance.')).toBeInTheDocument()

    const requestBody = JSON.parse(String(baseFetch.mock.calls.find(([url]) =>
      String(url) === '/api/sessions/session-live-replace/turns/stream')?.[1]?.body || '{}'))
    const completedTurn = {
      turn_id: 'turn-live-replaced',
      session_id: 'session-live-replace',
      user_message: 'Explain crop rotation.',
      answer: 'Authoritative final verified crop rotation guidance.',
      metadata: { client_operation_id: requestBody.client_operation_id },
      trace: { retrieved_docs: [], graph_hits: [], tool_invocations: [] },
    }
    await act(async () => {
      controller.enqueue(encode('answer.completed', { turn_id: completedTurn.turn_id, turn: completedTurn }))
      controller.close()
    })

    await waitFor(() => expect(screen.getByRole('button', { name: 'Ask' })).toBeInTheDocument())
    expect(screen.queryByText(/Unverified draft text/)).not.toBeInTheDocument()
    expect(screen.queryByText('Verified crop rotation guidance.')).not.toBeInTheDocument()
    expect(screen.getAllByText('Authoritative final verified crop rotation guidance.')).toHaveLength(1)
  })
})
