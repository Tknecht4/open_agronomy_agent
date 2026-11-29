import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StrictMode, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { LeafletFieldMap } from './LeafletFieldMap'
import { MAP_CATALOG_CHANGED_EVENT, MAP_PREFERENCES_KEY } from './mapPresentation'
import { estimatePolygonAcres, type FieldGeometry, type MapMode } from './fieldGeometry'

const leaf = vi.hoisted(() => ({
  maps: [] as any[],
  tiles: [] as any[],
  markers: [] as any[],
  polylines: [] as any[],
  regions: [] as any[],
  pointTooltips: [] as any[],
}))

vi.mock('leaflet', () => {
  const layer = () => ({ setStyle: vi.fn().mockReturnThis(), setLatLngs: vi.fn().mockReturnThis(), on: vi.fn().mockReturnThis(), off: vi.fn().mockReturnThis(), addTo: vi.fn().mockReturnThis(), clearLayers: vi.fn(), bindTooltip: vi.fn().mockReturnThis(), closeTooltip: vi.fn().mockReturnThis(), bindPopup: vi.fn().mockReturnThis() })
  return {
    default: {
      DomEvent: { stopPropagation: vi.fn() },
      map: () => {
        const events = new Map<string, (event: any) => void>()
        const activeLayers = new Set<any>()
        const map = {
          on: vi.fn((name: string, fn: (event: any) => void) => { events.set(name, fn) }),
          off: vi.fn((name: string) => { events.delete(name) }),
          fire: (name: string, event?: any) => events.get(name)?.(event),
          setView: vi.fn().mockReturnThis(),
          fitBounds: vi.fn(),
          getZoom: () => 12,
          getBounds: () => ({ getWest: () => -114, getSouth: () => 53, getEast: () => -113, getNorth: () => 54 }),
          registerLayer: (item: any) => { activeLayers.add(item) },
          hasLayer: vi.fn((item: any) => activeLayers.has(item)),
          removeLayer: vi.fn((item: any) => { activeLayers.delete(item) }),
          invalidateSize: vi.fn(),
          stop: vi.fn(),
          remove: vi.fn(),
          doubleClickZoom: { disable: vi.fn(), enable: vi.fn() },
        }
        leaf.maps.push(map)
        return map
      },
      control: {
        zoom: () => layer(),
        scale: () => layer(),
        layers: () => ({ ...layer(), getContainer: () => document.createElement('div'), addOverlay: vi.fn(), addBaseLayer: vi.fn(), removeLayer: vi.fn() }),
      },
      tileLayer: () => {
        const tile = layer()
        tile.addTo = vi.fn((map: any) => { map.registerLayer(tile); return tile })
        leaf.tiles.push(tile)
        return tile
      },
      layerGroup: layer,
      geoJSON: (feature: any) => {
        leaf.regions.push(feature)
        return layer()
      },
      circleMarker: () => {
        const marker = layer()
        marker.bindTooltip = vi.fn((content: any) => { leaf.pointTooltips.push(content); return marker })
        return marker
      },
      polyline: (latLngs: any, options?: any) => {
        const handlers = new Map<string, (event?: any) => void>()
        const poly = {
          ...layer(),
          latLngs,
          options,
          on: (name: string, fn: (event?: any) => void) => { handlers.set(name, fn); return poly },
          fire: (name: string, event?: any) => handlers.get(name)?.(event),
        }
        leaf.polylines.push(poly)
        return poly
      },
      polygon: layer,
      divIcon: (options: any) => ({ options }),
      marker: (latLng: [number, number], options: any) => {
        const handlers = new Map<string, (event?: any) => void>()
        let currentLatLng = { lat: latLng[0] + 0.01, lng: latLng[1] }
        const marker = {
          ...layer(),
          latLng,
          options,
          on: (name: string, fn: (event?: any) => void) => { handlers.set(name, fn); return marker },
          getLatLng: () => currentLatLng,
          setLatLng: (next: { lat: number; lng: number }) => { currentLatLng = next },
          drag: (target?: { lat: number; lng: number }) => {
            if (target) currentLatLng = target
            handlers.get('dragstart')?.()
            handlers.get('drag')?.()
            handlers.get('dragend')?.()
          },
          click: (event?: any) => handlers.get('click')?.(event),
        }
        leaf.markers.push(marker)
        return marker
      },
      latLngBounds: () => ({ isValid: () => true, pad: () => ({}) }),
    },
  }
})

const empty: FieldGeometry = { kind: 'none' }
const points = [
  { lat: 53.3, lon: -113.6 },
  { lat: 53.3, lon: -113.5 },
  { lat: 53.4, lon: -113.5 },
]
const polygon: FieldGeometry = { kind: 'polygon', points, acres: estimatePolygonAcres(points) }

const props = {
  scenarioId: 'central-alberta-barley',
  fieldLabel: 'Test field',
  regionalCandidates: [],
  regionalFeatureCollection: null,
  onStatusChange: vi.fn(),
}

function ControlledMap({ onFinishBoundary, onCancelDrawing }: { onFinishBoundary: () => void; onCancelDrawing: () => void }) {
  const [geometry, setGeometry] = useState<FieldGeometry>(empty)
  const [mode, setMode] = useState<MapMode>('boundary')
  return <LeafletFieldMap {...props} mode={mode} geometry={geometry} onGeometryChange={setGeometry}
    onFinishBoundary={() => { onFinishBoundary(); setMode('edit') }} onCancelDrawing={onCancelDrawing} />
}

const catalog = { layers: [{ id: 'canada_ecozones', label: 'Canada ecozones', system: 'Ecozone', source_url: 'https://example.test/source', color: '#477957', source_mode: 'arcgis', available_in_current_mode: true, installation_status: 'remote' }] }

beforeEach(() => {
  window.localStorage.clear()
  leaf.maps.length = 0
  leaf.tiles.length = 0
  leaf.markers.length = 0
  leaf.polylines.length = 0
  leaf.regions.length = 0
  leaf.pointTooltips.length = 0
  vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, json: async () => String(url) === '/api/geo/layers' ? catalog : ({ feature_collection: { type: 'FeatureCollection', features: [] } }) })))
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('field map interactions', () => {
  it('opens an unlocated workspace as a regional overview without creating field geometry', async () => {
    const change = vi.fn()
    await act(async () => { render(<LeafletFieldMap {...props} scenarioId="" mode="inspect" geometry={empty} onGeometryChange={change} />) })
    expect(leaf.maps[0].setView).toHaveBeenCalledWith([53, -100], 4)
    expect(change).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: 'Fit field' })).not.toBeInTheDocument()
  })

  it('lets a user undo a corner, finish only a valid boundary, then escape to cancel', () => {
    const finish = vi.fn()
    const cancel = vi.fn()
    render(<ControlledMap onFinishBoundary={finish} onCancelDrawing={cancel} />)
    const map = leaf.maps[0]
    expect(map.doubleClickZoom.disable).toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Finish boundary' })).toBeDisabled()
    for (const point of points) act(() => map.fire('click', { latlng: { lat: point.lat, lng: point.lon }, originalEvent: { detail: 1 } }))
    expect(screen.getByRole('button', { name: 'Finish boundary' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Undo corner' }))
    expect(screen.getByRole('button', { name: 'Finish boundary' })).toBeDisabled()
    act(() => map.fire('click', { latlng: { lat: 53.4, lng: -113.5 }, originalEvent: { detail: 1 } }))
    fireEvent.click(screen.getByRole('button', { name: 'Finish boundary' }))
    expect(finish).toHaveBeenCalledOnce()
    expect(map.doubleClickZoom.enable).toHaveBeenCalled()
    fireEvent.keyDown(screen.getByRole('application'), { key: 'Escape' })
    expect(cancel).toHaveBeenCalledOnce()
  })

  it('fits imported geometry once per field and does not snap back after a vertex drag', () => {
    const onGeometryChange = vi.fn()
    const { rerender } = render(<LeafletFieldMap {...props} fieldKey="field-a" mode="edit" geometry={empty} onGeometryChange={onGeometryChange} />)
    const map = leaf.maps[0]
    rerender(<LeafletFieldMap {...props} fieldKey="field-a" mode="edit" geometry={polygon} onGeometryChange={onGeometryChange} />)
    expect(map.fitBounds).toHaveBeenCalledTimes(1)
    expect(leaf.markers.slice(-3).every((marker) => marker.options.draggable)).toBe(true)
    act(() => leaf.markers.at(-3)?.drag())
    expect(onGeometryChange).toHaveBeenCalledWith(expect.objectContaining({ kind: 'polygon' }))
    expect(map.fitBounds).toHaveBeenCalledTimes(1)
    rerender(<LeafletFieldMap {...props} fieldKey="field-b" mode="edit" geometry={polygon} onGeometryChange={onGeometryChange} />)
    expect(map.fitBounds).toHaveBeenCalledTimes(2)
  })

  it('fits the selected field on the recreated map after StrictMode effect replay', () => {
    render(<StrictMode><LeafletFieldMap {...props} fieldKey="saved-field" mode="inspect" geometry={polygon} onGeometryChange={vi.fn()} /></StrictMode>)
    expect(leaf.maps).toHaveLength(2)
    expect(leaf.maps[0].fitBounds).toHaveBeenCalledOnce()
    expect(leaf.maps[1].fitBounds).toHaveBeenCalledOnce()
  })

  it('fits a field from the farm overview and refits it on another selection', () => {
    const base = { ...props, mode: 'inspect' as const, collectionKey: 'farm-a', collectionMaxZoom: 13, onGeometryChange: vi.fn(),
      fieldCollection: [{ id: 'field-a', name: 'Field A', geometry: polygon }] }
    const { rerender } = render(<LeafletFieldMap {...base} fieldKey="farm" geometry={empty} />)
    const map = leaf.maps[0]
    expect(map.fitBounds).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ maxZoom: 13 }))
    rerender(<LeafletFieldMap {...base} fieldKey="field-a" geometry={polygon} focusRequest={1} />)
    expect(map.fitBounds).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ maxZoom: 16 }))
    fireEvent.click(screen.getByRole('button', { name: 'Fit farm' }))
    expect(map.fitBounds).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ maxZoom: 13 }))
    rerender(<LeafletFieldMap {...base} fieldKey="field-a" geometry={polygon} focusRequest={2} />)
    expect(map.fitBounds).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ maxZoom: 16 }))
    rerender(<LeafletFieldMap {...base} fieldKey="farm" geometry={empty} />)
    expect(map.fitBounds).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ maxZoom: 13 }))
    expect(leaf.maps).toHaveLength(1)
  })

  it('renders an untrusted field name as text in the point tooltip', () => {
    const fieldLabel = '<img src=x onerror=alert(1)> Field'
    render(<LeafletFieldMap {...props} fieldLabel={fieldLabel} mode="inspect" geometry={{ kind: 'point', point: points[0] }} onGeometryChange={vi.fn()} />)
    expect(leaf.pointTooltips).toHaveLength(1)
    expect(leaf.pointTooltips[0]).toBeInstanceOf(HTMLElement)
    expect(leaf.pointTooltips[0].textContent).toBe(fieldLabel)
    expect(leaf.pointTooltips[0].querySelector('img')).toBeNull()
  })

  it('does not load imagery while offline and removes it when connectivity changes', () => {
    const onGeometryChange = vi.fn()
    const { rerender } = render(<LeafletFieldMap {...props} allowNetwork={false} mode="inspect" geometry={empty} onGeometryChange={onGeometryChange} />)
    expect(leaf.tiles[0].addTo).not.toHaveBeenCalled()
    expect(screen.getByText('Offline map')).toBeInTheDocument()
    rerender(<LeafletFieldMap {...props} allowNetwork mode="inspect" geometry={empty} onGeometryChange={onGeometryChange} />)
    expect(leaf.tiles[0].addTo).toHaveBeenCalledOnce()
    rerender(<LeafletFieldMap {...props} allowNetwork={false} mode="inspect" geometry={empty} onGeometryChange={onGeometryChange} />)
    expect(leaf.maps[0].removeLayer).toHaveBeenCalledWith(leaf.tiles[0])
  })

  it('resizes the Leaflet viewport when its panel expands and disconnects on unmount', () => {
    let resize!: () => void
    const disconnect = vi.fn()
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resize = callback }
      observe = vi.fn()
      disconnect = disconnect
    })
    const { unmount } = render(<LeafletFieldMap {...props} mode="inspect" geometry={empty} onGeometryChange={vi.fn()} />)
    act(() => resize())
    expect(leaf.maps[0].invalidateSize).toHaveBeenCalledWith({ pan: false, debounceMoveend: true })
    unmount()
    expect(disconnect).toHaveBeenCalledOnce()
  })

  it('ignores a stale regional response after the viewport moves', async () => {
    let resolveFirst!: (payload: any) => void
    const first = new Promise<any>((resolve) => { resolveFirst = resolve })
    const regionFetch = vi.fn()
      .mockReturnValueOnce(first)
      .mockResolvedValueOnce({ ok: true, json: async () => ({ feature_collection: { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: { type: 'Polygon', coordinates: [] }, properties: { layer_id: 'canada_ecozones', name: 'new' } }] } }) })
    const fetchMock = vi.fn((url) => String(url) === '/api/geo/layers'
      ? Promise.resolve({ ok: true, json: async () => catalog }) : regionFetch(url))
    vi.stubGlobal('fetch', fetchMock)
    render(<LeafletFieldMap {...props} mode="inspect" geometry={empty} onGeometryChange={vi.fn()} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Canada ecozones' }))
    await waitFor(() => expect(regionFetch).toHaveBeenCalledTimes(1))
    act(() => {
      leaf.maps[0].fire('moveend')
      leaf.maps[0].fire('moveend')
      leaf.maps[0].fire('moveend')
    })
    await waitFor(() => expect(regionFetch).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(leaf.regions.some((item) => item.properties.name === 'new')).toBe(true))
    resolveFirst({ ok: true, json: async () => ({ feature_collection: { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: { type: 'Polygon', coordinates: [] }, properties: { layer_id: 'canada_ecozones', name: 'stale' } }] } }) })
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(leaf.regions.some((item) => item.properties.name === 'stale')).toBe(false)
  })
  it('avoids invalid broad-viewport requests and resumes after zooming in', async () => {
    const request = vi.fn(async (url) => ({ ok: true, json: async () => String(url) === '/api/geo/layers' ? catalog : ({ feature_collection: { type: 'FeatureCollection', features: [] } }) }))
    vi.stubGlobal('fetch', request)
    render(<LeafletFieldMap {...props} mode="inspect" geometry={empty} onGeometryChange={vi.fn()} />)
    const map = leaf.maps[0]
    const closeBounds = map.getBounds
    map.getBounds = () => ({ getWest: () => -130, getEast: () => -70, getSouth: () => 37, getNorth: () => 65 })
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Canada ecozones' }))
    await screen.findByText('Zoom in for detailed context')
    expect(request.mock.calls.some(([url]) => String(url).includes('/api/geo/regions'))).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Retry sources' }))
    await waitFor(() => expect(screen.getByText('Zoom in for detailed context')).toBeInTheDocument())
    expect(request.mock.calls.some(([url]) => String(url).includes('/api/geo/regions'))).toBe(false)
    map.getBounds = closeBounds
    act(() => map.fire('moveend'))
    await waitFor(() => expect(request.mock.calls.some(([url]) => String(url).includes('/api/geo/regions'))).toBe(true))
    await screen.findByText('No match in view')
  })

  it('keeps installation integrity failures distinct from offline sources', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ layers: [
      { ...catalog.layers[0], id: 'soil', label: 'Prairie soil', source_mode: 'local_sqlite', available_in_current_mode: false, installation_status: 'integrity_failed' },
      { ...catalog.layers[0], available_in_current_mode: false },
    ] }) })))
    render(<LeafletFieldMap {...props} mode="inspect" geometry={empty} allowNetwork={false} onGeometryChange={vi.fn()} />)
    await screen.findByText('Source integrity failed · repair installation')
    expect(screen.getByText('Offline · connection required')).toBeInTheDocument()
    expect(screen.queryByText('Online only')).not.toBeInTheDocument()
  })

  it('changes basemap style without moving the viewport or changing the field', async () => {
    const changed = vi.fn()
    render(<LeafletFieldMap {...props} fieldKey="saved-field" mode="inspect" geometry={polygon} onGeometryChange={changed} />)
    const map = leaf.maps[0]
    const fitted = map.fitBounds.mock.calls.length
    const centered = map.setView.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Streets' }))
    expect(leaf.tiles).toHaveLength(2)
    expect(map.removeLayer).toHaveBeenCalledWith(leaf.tiles[0])
    expect(leaf.tiles[1].addTo).toHaveBeenCalledWith(map)
    fireEvent.click(screen.getByRole('button', { name: 'Simple' }))
    expect(map.removeLayer).toHaveBeenCalledWith(leaf.tiles[1])
    expect(map.fitBounds).toHaveBeenCalledTimes(fitted)
    expect(map.setView).toHaveBeenCalledTimes(centered)
    expect(changed).not.toHaveBeenCalled()
  })

  it('stops viewport requests and ignores their results when all layers are hidden', async () => {
    let release!: (response: unknown) => void
    const request = new Promise(resolve => { release = resolve })
    const regionFetch = vi.fn(() => request)
    vi.stubGlobal('fetch', vi.fn((url) => String(url) === '/api/geo/layers'
      ? Promise.resolve({ ok: true, json: async () => catalog }) : regionFetch()))
    render(<LeafletFieldMap {...props} mode="inspect" geometry={empty} onGeometryChange={vi.fn()} />)
    const layer = await screen.findByRole('checkbox', { name: 'Canada ecozones' })
    expect(layer).not.toBeChecked()
    expect(regionFetch).not.toHaveBeenCalled()
    fireEvent.click(layer)
    await waitFor(() => expect(regionFetch).toHaveBeenCalledOnce())
    fireEvent.click(screen.getByRole('button', { name: 'Reset map display' }))
    expect(layer).not.toBeChecked()
    act(() => leaf.maps[0].fire('moveend'))
    await act(async () => { release({ ok: true, json: async () => ({ feature_collection: { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: { type: 'Polygon', coordinates: [] }, properties: { layer_id: 'canada_ecozones' } }] } }) }); await request })
    expect(regionFetch).toHaveBeenCalledOnce()
    expect(leaf.regions).toHaveLength(0)
  })

  it('closes appearance controls before Escape cancels a drawing', () => {
    const cancel = vi.fn()
    render(<LeafletFieldMap {...props} mode="boundary" geometry={polygon} onGeometryChange={vi.fn()} onCancelDrawing={cancel} />)
    const summary = screen.getByLabelText('Map appearance and layers')
    const menu = summary.closest('details')!
    menu.open = true
    fireEvent.keyDown(summary, { key: 'Escape' })
    expect(menu.open).toBe(false)
    expect(cancel).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByRole('application'), { key: 'Escape' })
    expect(cancel).toHaveBeenCalledOnce()
  })

  it('clears saved legacy defaults on upgrade and retains subsequent explicit layer selections', async () => {
    window.localStorage.setItem(MAP_PREFERENCES_KEY, JSON.stringify({
      style: 'streets', layers: ['canada_ecozones', 'nrcs_mlra', 'epa_l3_us'], opacity: 55,
    }))
    const mapProps = { ...props, mode: 'inspect' as const, geometry: empty, onGeometryChange: vi.fn() }
    const first = render(<LeafletFieldMap {...mapProps} />)
    const layer = await screen.findByRole('checkbox', { name: 'Canada ecozones' })
    expect(layer).not.toBeChecked()
    expect(screen.getByRole('button', { name: 'Streets' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(layer)
    first.unmount()
    render(<LeafletFieldMap {...mapProps} />)
    expect(await screen.findByRole('checkbox', { name: 'Canada ecozones' })).toBeChecked()
  })

  it('changes layer shading without rebuilding source geometry', async () => {
    const features = [{ type: 'Feature', geometry: { type: 'Polygon', coordinates: [] }, properties: { layer_id: 'canada_ecozones', name: 'Zone' } }]
    vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, json: async () => String(url) === '/api/geo/layers' ? catalog : { feature_collection: { type: 'FeatureCollection', features } } })))
    render(<LeafletFieldMap {...props} mode="inspect" geometry={polygon} onGeometryChange={vi.fn()} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Canada ecozones' }))
    await waitFor(() => expect(leaf.regions).toHaveLength(1))
    fireEvent.change(screen.getByRole('slider', { name: 'Layer shading' }), { target: { value: '60' } })
    expect(leaf.regions).toHaveLength(1)
  })

  it('syncs basemap style and layer selection across mounted maps', async () => {
    render(<>
      <LeafletFieldMap {...props} fieldKey="farm-map" mode="inspect" geometry={empty} onGeometryChange={vi.fn()} />
      <LeafletFieldMap {...props} fieldKey="setup-map" mode="inspect" geometry={empty} showContextLayers={false} onGeometryChange={vi.fn()} />
    </>)
    const streetsButtons = screen.getAllByRole('button', { name: 'Streets' })
    expect(streetsButtons).toHaveLength(2)
    fireEvent.click(streetsButtons[0])
    expect(streetsButtons[0]).toHaveAttribute('aria-pressed', 'true')
    expect(streetsButtons[1]).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Map display style')).toBeInTheDocument()
  })

  it('edits vertices on imported geojson boundaries while preserving holes', () => {
    const outer = [[-113.6, 53.3], [-113.5, 53.3], [-113.5, 53.4], [-113.6, 53.3]]
    const hole = [[-113.58, 53.32], [-113.56, 53.32], [-113.56, 53.34], [-113.58, 53.32]]
    const geojsonField: FieldGeometry = {
      kind: 'geojson',
      geojson: { type: 'Polygon', coordinates: [outer, hole] },
      acres: 100,
    }
    const onGeometryChange = vi.fn()
    render(<LeafletFieldMap {...props} fieldKey="imported-holes" mode="edit" geometry={geojsonField} onGeometryChange={onGeometryChange} />)
    const vertexMarkers = leaf.markers.filter(marker => String(marker.options.icon?.options?.className || '').includes('field-vertex-icon'))
    const midpointMarkers = leaf.markers.filter(marker => String(marker.options.icon?.options?.className || '').includes('field-midpoint-icon'))
    expect(vertexMarkers).toHaveLength(6)
    expect(midpointMarkers).toHaveLength(6)
    expect(vertexMarkers.every(marker => marker.options.draggable)).toBe(true)
    expect(midpointMarkers.every(marker => marker.options.draggable)).toBe(true)
    expect(vertexMarkers.every(marker => typeof marker.options.title === 'string' && marker.options.title.length > 0)).toBe(true)
    expect(midpointMarkers.every(marker => typeof marker.options.title === 'string' && marker.options.title.includes('Add corner'))).toBe(true)
    expect(vertexMarkers[0].options.icon.options).toMatchObject({ iconSize: [20, 20], iconAnchor: [10, 10] })
    expect(midpointMarkers[0].options.icon.options).toMatchObject({ iconSize: [18, 18], iconAnchor: [9, 9] })
    act(() => vertexMarkers[0].drag())
    expect(onGeometryChange).toHaveBeenCalledWith(expect.objectContaining({
      kind: 'geojson',
      geojson: expect.objectContaining({
        type: 'Polygon',
        coordinates: expect.arrayContaining([hole]),
      }),
    }))
  })

  it('inserts a vertex in one gesture when dragging a midpoint and on edge click', () => {
    const onGeometryChange = vi.fn()
    render(<LeafletFieldMap {...props} fieldKey="edit-field" mode="edit" geometry={polygon} onGeometryChange={onGeometryChange} />)
    const midpoints = leaf.markers.filter(marker => String(marker.options.icon?.options?.className || '').includes('field-midpoint-icon'))
    expect(midpoints).toHaveLength(3)
    act(() => {
      midpoints[0].drag({ lat: 53.305, lng: -113.55 })
      midpoints[0].click({ originalEvent: {} })
    })
    expect(onGeometryChange).toHaveBeenCalledTimes(1)
    expect(onGeometryChange.mock.calls[0][0]).toMatchObject({
      kind: 'polygon',
      points: [
        points[0],
        { lat: 53.305, lon: -113.55 },
        points[1],
        points[2],
      ],
    })

    const edgeTargets = leaf.polylines.filter(poly => poly.options?.className === 'field-edge-hit-target')
    expect(edgeTargets).toHaveLength(3)
    act(() => edgeTargets[1].fire('click', { latlng: { lat: 53.36, lng: -113.5 }, originalEvent: { detail: 1 } }))
    expect(onGeometryChange).toHaveBeenCalledTimes(2)
    expect(onGeometryChange.mock.calls[1][0]).toMatchObject({
      kind: 'polygon',
      points: [
        points[0],
        points[1],
        { lat: 53.36, lon: -113.5 },
        points[2],
      ],
    })
  })

  it('supports undo/redo toolbar buttons, keyboard shortcuts, and hiding duplicate cancel', () => {
    const onUndo = vi.fn()
    const onRedo = vi.fn()
    const onCancelDrawing = vi.fn()
    render(
      <LeafletFieldMap
        {...props}
        mode="edit"
        geometry={polygon}
        onGeometryChange={vi.fn()}
        onUndo={onUndo}
        onRedo={onRedo}
        canUndo
        canRedo
        onCancelDrawing={onCancelDrawing}
        hideCancelAction
      />,
    )
    expect(screen.queryByRole('button', { name: 'Cancel drawing' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Undo boundary edit' }))
    fireEvent.click(screen.getByRole('button', { name: 'Redo boundary edit' }))
    expect(onUndo).toHaveBeenCalledTimes(1)
    expect(onRedo).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(screen.getByRole('application'), { key: 'z', ctrlKey: true })
    fireEvent.keyDown(screen.getByRole('application'), { key: 'z', ctrlKey: true, shiftKey: true })
    expect(onUndo).toHaveBeenCalledTimes(2)
    expect(onRedo).toHaveBeenCalledTimes(2)
  })

  it('hides duplicate bottom-bar undo/redo buttons when hideUndoRedoActions is true while keeping keyboard shortcuts', () => {
    const onUndo = vi.fn()
    const onRedo = vi.fn()
    render(
      <LeafletFieldMap
        {...props}
        mode="edit"
        geometry={polygon}
        onGeometryChange={vi.fn()}
        onUndo={onUndo}
        onRedo={onRedo}
        canUndo
        canRedo
        hideUndoRedoActions
      />,
    )
    expect(screen.queryByRole('button', { name: 'Undo boundary edit' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Redo boundary edit' })).not.toBeInTheDocument()
    expect(screen.queryByText('Context, not field measurements.')).not.toBeInTheDocument()
    fireEvent.keyDown(screen.getByRole('application'), { key: 'z', ctrlKey: true })
    fireEvent.keyDown(screen.getByRole('application'), { key: 'z', ctrlKey: true, shiftKey: true })
    expect(onUndo).toHaveBeenCalledTimes(1)
    expect(onRedo).toHaveBeenCalledTimes(1)
  })

  it('shows Install map data packs shortcut for uninstalled layers and refreshes on MAP_CATALOG_CHANGED_EVENT', async () => {
    let installed = false
    const fetchMock = vi.fn(async (url) => {
      if (String(url) === '/api/geo/layers') {
        return {
          ok: true,
          json: async () => ({
            layers: [
              {
                id: 'ab_detailed_soil',
                label: 'Alberta soils',
                system: 'Soil',
                source_url: 'https://example.test/soil',
                color: '#8f6b32',
                source_mode: 'local_sqlite',
                available_in_current_mode: installed,
                installation_status: installed ? 'installed' : 'not_installed',
              },
            ],
          }),
        }
      }
      return { ok: true, json: async () => ({ feature_collection: { type: 'FeatureCollection', features: [] } }) }
    })
    vi.stubGlobal('fetch', fetchMock)
    const onManageDataPacks = vi.fn()
    render(<LeafletFieldMap {...props} mode="inspect" geometry={empty} onGeometryChange={vi.fn()} onManageDataPacks={onManageDataPacks} />)
    const installButton = await screen.findByRole('button', { name: 'Install map data packs →' })
    fireEvent.click(installButton)
    expect(onManageDataPacks).toHaveBeenCalledOnce()

    installed = true
    act(() => { window.dispatchEvent(new CustomEvent(MAP_CATALOG_CHANGED_EVENT)) })
    expect(await screen.findByRole('checkbox', { name: 'Alberta soils' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Install map data packs →' })).not.toBeInTheDocument()
  })

})
