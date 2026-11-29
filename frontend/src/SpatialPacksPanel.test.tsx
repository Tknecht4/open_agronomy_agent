import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  MAP_CATALOG_CHANGED_EVENT,
  SpatialPacksPanel,
  type SpatialPackCatalogResponse,
} from './SpatialPacksPanel'

const jsonResponse = (payload: unknown, status = 200): Response =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
    text: async () => JSON.stringify(payload),
  }) as Response

const baseCatalog = (overrides?: Partial<SpatialPackCatalogResponse>): SpatialPackCatalogResponse => ({
  schema_version: 'open_agronomy_agent.spatial_packs.v1',
  network_mode: 'online',
  install_allowed: true,
  storage_location: '~/Library/Application Support/Open Agronomy/spatial-packs',
  packs: [
    {
      profile_id: 'prairie-dss-v1',
      label: 'Prairie Detailed Soil Survey (AB / SK / MB)',
      description: 'Offline AB, SK, and MB Detailed Soil Survey polygons.',
      layers: [
        { id: 'ab_detailed_soil', label: 'Alberta Detailed Soil Survey', source_id: 'ab', status: 'not_installed' },
        { id: 'sk_detailed_soil', label: 'Saskatchewan Detailed Soil Survey', source_id: 'sk', status: 'not_installed' },
      ],
      required_disk_mb: 1431,
      estimated_download_mb: 438,
      status: 'not_installed',
      installed_path: null,
      verified_at: null,
      managed: true,
      errors: [],
      job: null,
    },
    {
      profile_id: 'field-location-v1',
      label: 'Canada & U.S. Administrative Boundaries',
      description: 'Offline Canadian and U.S. administrative boundaries.',
      layers: [
        { id: 'ca_statcan_2021_provinces_territories', label: 'Canadian Provinces', source_id: 'pr', status: 'installed' },
      ],
      required_disk_mb: 1145,
      estimated_download_mb: 141,
      status: 'installed',
      installed_path: '~/Library/Application Support/Open Agronomy/spatial-packs/field-location-v1',
      verified_at: '2026-11-29T12:00:00+00:00',
      managed: true,
      errors: [],
      job: null,
    },
  ],
  ...overrides,
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('SpatialPacksPanel', () => {
  it('renders durable app-data notice, pack statuses, disk requirements, and included layers', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse(baseCatalog())))

    render(<SpatialPacksPanel />)

    expect(
      await screen.findByText(/Installed once in your local app data folder/i),
    ).toBeInTheDocument()
    expect(screen.getByText('Prairie Detailed Soil Survey (AB / SK / MB)')).toBeInTheDocument()
    expect(screen.getByText('Canada & U.S. Administrative Boundaries')).toBeInTheDocument()
    expect(screen.getByText(/1\.4 GB free required/)).toBeInTheDocument()
    expect(screen.getByText('Alberta Detailed Soil Survey')).toBeInTheDocument()
    expect(screen.getByText('1/2 installed')).toBeInTheDocument()
  })

  it('installs a pack, polls live progress, and dispatches map-catalog-changed on completion', async () => {
    let getCount = 0
    const initial = baseCatalog()
    const installing = baseCatalog({
      packs: [
        {
          ...initial.packs[0],
          status: 'installing',
          job: {
            stage: 'downloading',
            message: 'Downloading pinned official source archives...',
            started_at: '2026-11-29T12:00:00+00:00',
            finished_at: null,
            error: null,
          },
        },
        initial.packs[1],
      ],
    })
    const installed = baseCatalog({
      packs: [
        {
          ...initial.packs[0],
          status: 'installed',
          installed_path: '~/Library/Application Support/Open Agronomy/spatial-packs/prairie-dss-v1',
          verified_at: '2026-11-29T12:02:00+00:00',
          layers: initial.packs[0].layers.map((layer) => ({ ...layer, status: 'installed' })),
          job: {
            stage: 'completed',
            message: 'Spatial data pack installed and verified.',
            started_at: '2026-11-29T12:00:00+00:00',
            finished_at: '2026-11-29T12:02:00+00:00',
            error: null,
          },
        },
        initial.packs[1],
      ],
    })

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/geo/packs/prairie-dss-v1/install' && init?.method === 'POST') {
        return jsonResponse({ status: 'installing', pack: installing.packs[0] }, 202)
      }
      if (url === '/api/geo/packs') {
        getCount += 1
        if (getCount === 1) return jsonResponse(initial)
        if (getCount === 2) return jsonResponse(installing)
        return jsonResponse(installed)
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const events: Event[] = []
    const listener = (event: Event) => events.push(event)
    window.addEventListener(MAP_CATALOG_CHANGED_EVENT, listener)

    try {
      render(<SpatialPacksPanel pollIntervalMs={20} />)

      const installButton = await screen.findByRole('button', { name: /Install pack/i })
      fireEvent.click(installButton)

      expect(await screen.findByText('Downloading source files')).toBeInTheDocument()
      expect(screen.getByText('Downloading pinned official source archives...')).toBeInTheDocument()

      await waitFor(() => {
        expect(screen.getByText('2/2 installed')).toBeInTheDocument()
      })
      expect(events.length).toBeGreaterThanOrEqual(1)
    } finally {
      window.removeEventListener(MAP_CATALOG_CHANGED_EVENT, listener)
    }
  })

  it('verifies and removes a managed pack and dispatches map-catalog-changed on removal', async () => {
    const initial = baseCatalog()
    const afterRemove = baseCatalog({
      packs: [
        initial.packs[0],
        {
          ...initial.packs[1],
          status: 'not_installed',
          installed_path: null,
          verified_at: null,
          layers: initial.packs[1].layers.map((layer) => ({ ...layer, status: 'not_installed' })),
        },
      ],
    })

    let removed = false
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/geo/packs/field-location-v1/verify' && init?.method === 'POST') {
        return jsonResponse({
          profile_id: 'field-location-v1',
          status: 'installed',
          verified: true,
          verified_at: '2026-11-29T12:05:00+00:00',
          errors: [],
          pack: initial.packs[1],
        })
      }
      if (url === '/api/geo/packs/field-location-v1' && init?.method === 'DELETE') {
        removed = true
        return jsonResponse({ status: 'removed', pack: afterRemove.packs[1] })
      }
      if (url === '/api/geo/packs') {
        return jsonResponse(removed ? afterRemove : initial)
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)

    const events: Event[] = []
    const listener = (event: Event) => events.push(event)
    window.addEventListener(MAP_CATALOG_CHANGED_EVENT, listener)

    try {
      render(<SpatialPacksPanel />)

      const verifyBtn = await screen.findByRole('button', { name: /^Verify$/i })
      fireEvent.click(verifyBtn)
      expect(await screen.findByText(/Verified against pinned source and pack checksums/i)).toBeInTheDocument()

      const removeBtn = screen.getByRole('button', { name: /^Remove$/i })
      fireEvent.click(removeBtn)

      await waitFor(() => {
        expect(screen.getByText('0/2 installed')).toBeInTheDocument()
      })
      expect(events.length).toBeGreaterThanOrEqual(1)
    } finally {
      window.removeEventListener(MAP_CATALOG_CHANGED_EVENT, listener)
    }
  })

  it('shows offline notice, disables install in offline mode, and hides Remove for unmanaged packs', async () => {
    const offlineCatalog = baseCatalog({
      network_mode: 'offline',
      install_allowed: false,
      packs: [
        baseCatalog().packs[0],
        {
          ...baseCatalog().packs[1],
          managed: false,
        },
      ],
    })
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse(offlineCatalog)))

    render(<SpatialPacksPanel />)

    expect(await screen.findByText(/Offline mode is active/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Install pack/i })).toBeDisabled()
    expect(screen.getByText('External override')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Remove$/i })).not.toBeInTheDocument()
  })
})
