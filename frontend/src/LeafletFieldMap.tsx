import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import './LeafletFieldMap.css'
import { MapPresentationControls } from './MapPresentationControls'
import {
  BASEMAPS,
  curatedMapLayers,
  mapPreferencesEqual,
  readMapPreferences,
  safeSourceUrl,
  saveMapPreferences,
  subscribeMapCatalogChanged,
  subscribeMapPreferences,
  type BasemapStyle,
  type MapLayerChoice,
  type MapPreferences,
} from './mapPresentation'
import {
  boundaryPoints,
  editableBoundaryRings,
  estimateCompleteBoundaryAcres,
  estimatePolygonAcres,
  fieldGeometryGeoJson,
  fieldGeometryIssue,
  polygonSelfIntersects,
  updateBoundaryRing,
  type FieldGeometry,
  type FieldPoint,
  type MapMode,
} from './fieldGeometry'

type RegionalCandidate = {
  system: string
  code: string
}

type GeoJsonFeatureCollection = {
  type: 'FeatureCollection'
  features: Array<{
    type: 'Feature'
    geometry: GeoJsonGeometry
    properties?: Record<string, unknown>
  }>
}

type GeoJsonGeometry = {
  type: string
  coordinates: unknown
}

export type MapField = { id: string; name: string; geometry: FieldGeometry }
const retainedViewports = new Map<string, { center: L.LatLngTuple; zoom: number }>()
const noFields: MapField[] = []

type LeafletFieldMapProps = {
  analyticalOverlay?: { url: string; bounds: [[number, number], [number, number]]; opacity: number }
  fieldCollection?: MapField[]
  collectionKey?: string
  collectionMaxZoom?: number
  onSelectField?: (id: string) => void
  viewportKey?: string
  mode: MapMode
  scenarioId: string
  fieldLabel: string
  geometry: FieldGeometry
  regionalCandidates: RegionalCandidate[]
  regionalFeatureCollection: GeoJsonFeatureCollection | null
  onGeometryChange: (geometry: FieldGeometry) => void
  onStatusChange: (status: string) => void
  /** Stable identity of the selected field. Changing it fits that field once. */
  fieldKey?: string
  /** Changing this also fits the field when its identity stays the same. */
  focusRequest?: number
  onFinishBoundary?: () => void
  onCancelDrawing?: () => void
  hideCancelAction?: boolean
  hideUndoRedoActions?: boolean
  scrollWheelZoom?: boolean
  onUndo?: () => void
  onRedo?: () => void
  canUndo?: boolean
  canRedo?: boolean
  onManageDataPacks?: () => void
  allowNetwork?: boolean
  showContextLayers?: boolean
  onLayerSelectionChange?: (ids: string[]) => void
}

const MAX_INTERACTIVE_EDIT_VERTICES = 400
const PANE_Z_INDEX = {
  regionalPane: '320',
  imageryPane: '350',
  fieldsPane: '420',
  editPane: '460',
} as const

const ensureMapPanes = (map: L.Map) => {
  if (typeof map.createPane !== 'function') return
  for (const [name, zIndex] of Object.entries(PANE_Z_INDEX)) {
    const pane = map.getPane?.(name) || map.createPane(name)
    if (pane) pane.style.zIndex = zIndex
  }
}

const mapPaneOption = (map: L.Map | null, name: keyof typeof PANE_Z_INDEX) =>
  map?.getPane?.(name) ? { pane: name } : {}

const scenarioViews: Record<string, { center: [number, number]; zoom: number }> = {
  'central-alberta-barley': { center: [53.3, -113.6], zoom: 12 },
  'abbotsford-capability': { center: [49.05, -122.3], zoom: 12 },
  'regina-thematic-soil': { center: [50.45, -104.73], zoom: 12 },
  'canola-acidity': { center: [49.87, -99.95], zoom: 11 },
  'iowa-phosphorus': { center: [42.03, -93.72], zoom: 12 },
  'irrigated-salinity': { center: [42.9, -114.4], zoom: 12 },
}
// An unlocated workspace starts with a regional overview, without inventing a field.
const overviewView: { center: [number, number]; zoom: number } = { center: [53, -100], zoom: 4 }

const toLatLng = (point: FieldPoint): L.LatLngTuple => [point.lat, point.lon]

const pointLabel = (point: FieldPoint) => `${point.lat.toFixed(5)}, ${point.lon.toFixed(5)}`

const applyMarkerAccessibility = (marker: L.Marker, label: string) => {
  const apply = () => {
    const element = marker.getElement?.()
    if (!element) return
    element.setAttribute('aria-label', label)
    element.setAttribute('role', 'button')
  }
  marker.on('add', apply)
  apply()
}

export function LeafletFieldMap({
  mode,
  scenarioId,
  fieldLabel,
  geometry,
  regionalCandidates,
  regionalFeatureCollection,
  onGeometryChange,
  onStatusChange,
  fieldKey,
  onFinishBoundary,
  onCancelDrawing,
  hideCancelAction = false,
  hideUndoRedoActions = false,
  scrollWheelZoom = true,
  onUndo,
  onRedo,
  canUndo = false,
  canRedo = false,
  onManageDataPacks,
  allowNetwork = true,
  showContextLayers = true,
  onLayerSelectionChange,
  fieldCollection = noFields, collectionKey, collectionMaxZoom = 16, onSelectField, viewportKey, analyticalOverlay, focusRequest,
}: LeafletFieldMapProps) {
  const [viewportFeatures, setViewportFeatures] = useState<GeoJsonFeatureCollection | null>(null)
  const [drawingFinished, setDrawingFinished] = useState(false)
  const [preferences, setPreferences] = useState(readMapPreferences)
  const preferencesRef = useRef(preferences)
  preferencesRef.current = preferences
  const [catalog, setCatalog] = useState<MapLayerChoice[]>([])
  const [catalogStatus, setCatalogStatus] = useState<'loading' | 'ready' | 'error'>(showContextLayers ? 'loading' : 'ready')
  const [layerErrors, setLayerErrors] = useState<Record<string, string>>({})
  const [regionsLoading, setRegionsLoading] = useState(false)
  const [regionsZoomRequired, setRegionsZoomRequired] = useState(false)
  const [tileError, setTileError] = useState(false)
  const [retry, setRetry] = useState(0)
  const updatePreferences = useCallback((next: MapPreferences) => {
    setPreferences(current => (mapPreferencesEqual(current, next) ? current : next))
    saveMapPreferences(next)
  }, [])
  useEffect(() => subscribeMapPreferences(next => {
    setPreferences(current => (mapPreferencesEqual(current, next) ? current : next))
  }), [])
  const curatedCatalog = useMemo(() => curatedMapLayers(catalog, allowNetwork), [catalog, allowNetwork])
  const activeLayers = useMemo(() => {
    if (!showContextLayers) return []
    return preferences.layers.filter(id => curatedCatalog.some(layer =>
      layer.id === id && layer.available_in_current_mode && (allowNetwork || layer.source_mode === 'local_sqlite')))
  }, [showContextLayers, preferences.layers, curatedCatalog, allowNetwork])
  const activeLayerKey = activeLayers.join(',')
  const activeLayersRef = useRef(activeLayers)
  activeLayersRef.current = activeLayers
  const previousActiveLayersRef = useRef<string[]>([])
  const loadRegionsRef = useRef<() => void>(() => {})
  const selectionCallbackRef = useRef(onLayerSelectionChange)
  selectionCallbackRef.current = onLayerSelectionChange
  const effectiveStyle = allowNetwork ? preferences.style : 'simple'
  useEffect(() => {
    selectionCallbackRef.current?.(activeLayers)
    const previous = previousActiveLayersRef.current
    previousActiveLayersRef.current = activeLayers
    if (!activeLayers.length) {
      setViewportFeatures(null)
      setLayerErrors({})
      setRegionsLoading(false)
      setRegionsZoomRequired(false)
      loadRegionsRef.current()
      return
    }
    const addedLayer = activeLayers.some(id => !previous.includes(id))
    const activeSet = new Set(activeLayers)
    setViewportFeatures(current => current ? {
      type: 'FeatureCollection',
      features: current.features.filter(feature => activeSet.has(String(feature.properties?.layer_id || ''))),
    } : null)
    setLayerErrors(current => Object.fromEntries(Object.entries(current).filter(([id]) => activeSet.has(id))))
    if (addedLayer) {
      loadRegionsRef.current()
    }
  }, [activeLayerKey])
  useEffect(() => {
    if (!showContextLayers) {
      setCatalog([])
      setCatalogStatus('ready')
      return
    }
    const controller = new AbortController()
    setCatalogStatus('loading')
    fetch('/api/geo/layers', { signal: controller.signal }).then(response => {
      if (!response.ok) throw new Error('Layer catalog unavailable')
      return response.json()
    }).then(payload => {
      if (controller.signal.aborted) return
      if (!Array.isArray(payload.layers)) throw new Error('Invalid layer catalog')
      const layers: MapLayerChoice[] = payload.layers.filter(
        (layer: MapLayerChoice) => typeof layer.id === 'string' && typeof layer.label === 'string',
      )
      setCatalog(layers)
      const knownIds = new Set(layers.map(layer => layer.id))
      const current = preferencesRef.current
      const selected = current.layers.filter(id => knownIds.has(id))
      if (selected.length !== current.layers.length) {
        updatePreferences({ ...current, layers: selected })
      }
      setCatalogStatus('ready')
    }).catch(() => { if (!controller.signal.aborted) { setCatalog([]); setCatalogStatus('error') } })
    return () => controller.abort()
  }, [allowNetwork, retry, showContextLayers])
  useEffect(() => {
    if (!showContextLayers) return
    return subscribeMapCatalogChanged(() => {
      setRetry(value => value + 1)
      loadRegionsRef.current()
    })
  }, [showContextLayers])
  const containerRef = useRef<HTMLDivElement | null>(null)
  const mapRef = useRef<L.Map | null>(null)
  const collectionLayerRef = useRef<L.LayerGroup | null>(null)
  const collectionFitRef = useRef<string | null>(null)
  const selectFieldRef = useRef(onSelectField)
  selectFieldRef.current = onSelectField
  const drawLayerRef = useRef<L.LayerGroup | null>(null)
  const regionLayersRef = useRef(new Map<string, L.LayerGroup>())
  const regionStyleTargetsRef = useRef<Array<{ layer: L.GeoJSON; selected: boolean }>>([])
  const basemapLayersRef = useRef(new Map<BasemapStyle, L.TileLayer>())
  const modeRef = useRef(mode)
  const geometryRef = useRef<FieldGeometry>(geometry)
  const onGeometryChangeRef = useRef(onGeometryChange)
  const onStatusChangeRef = useRef(onStatusChange)
  const fittedFieldKeyRef = useRef<string | null>(null)
  const lastFocusRequestRef = useRef(focusRequest)
  const selectedFieldKeyRef = useRef(fieldKey ?? scenarioId)
  const previousModeRef = useRef(mode)
  const drawingFinishedRef = useRef(false)

  const selectedCodeKey = JSON.stringify(regionalCandidates.map(candidate => candidate.code).sort())
  const selectedCodes = useMemo(() => new Set<string>(JSON.parse(selectedCodeKey)), [selectedCodeKey])
  const visibleFeatures = useMemo(() => {
    const features = [...(viewportFeatures?.features || [])]
    const seen = new Set(
      features.map((feature) => {
        const properties = feature.properties || {}
        return `${properties.layer_id || ''}:${properties.code || ''}:${properties.name || ''}`
      }),
    )
    for (const feature of regionalFeatureCollection?.features || []) {
      const properties = feature.properties || {}
      const key = `${properties.layer_id || ''}:${properties.code || ''}:${properties.name || ''}`
      if (!seen.has(key)) {
        seen.add(key)
        features.push(feature)
      }
    }
    return { type: 'FeatureCollection' as const, features: features.filter(feature => activeLayers.includes(String(feature.properties?.layer_id || ''))) }
  }, [regionalFeatureCollection, viewportFeatures, activeLayerKey])
  const visibleCounts = useMemo(() => visibleFeatures.features.reduce<Record<string, number>>((counts, feature) => {
    const id = String(feature.properties?.layer_id || '')
    counts[id] = (counts[id] || 0) + 1
    return counts
  }, {}), [visibleFeatures])
  useEffect(() => {
    modeRef.current = mode
    if (mode !== 'boundary' || previousModeRef.current !== 'boundary') {
      drawingFinishedRef.current = false
      setDrawingFinished(false)
    }
    previousModeRef.current = mode
  }, [mode])

  useEffect(() => {
    geometryRef.current = geometry
  }, [geometry])

  useEffect(() => {
    selectedFieldKeyRef.current = fieldKey ?? scenarioId
  }, [fieldKey, scenarioId])

  useEffect(() => {
    onGeometryChangeRef.current = onGeometryChange
    onStatusChangeRef.current = onStatusChange
  }, [onGeometryChange, onStatusChange])

  useEffect(() => {
    if (!containerRef.current || mapRef.current) {
      return
    }
    const view = (viewportKey && retainedViewports.get(viewportKey)) || scenarioViews[scenarioId] || overviewView
    const map = L.map(containerRef.current, {
      zoomControl: false,
      attributionControl: true,
      scrollWheelZoom,
    }).setView(view.center, view.zoom)
    ensureMapPanes(map)
    L.control.zoom({ position: 'bottomright' }).addTo(map)
    L.control.scale({ position: 'bottomleft', imperial: false }).addTo(map)
    // Constructing a tile layer does not fetch it; only the chosen online style is added.
    basemapLayersRef.current.set('satellite', L.tileLayer(BASEMAPS.satellite.url, {
      maxZoom: 19, attribution: BASEMAPS.satellite.attribution,
    }))
    collectionLayerRef.current = L.layerGroup().addTo(map)
    const drawLayer = L.layerGroup().addTo(map)
    drawLayerRef.current = drawLayer
    mapRef.current = map

    map.on('click', (event: L.LeafletMouseEvent) => {
      // The second click of a double click is not another intended vertex.
      if (event.originalEvent?.detail > 1) return
      const point = { lat: event.latlng.lat, lon: event.latlng.lng }
      if (modeRef.current === 'point') {
        fittedFieldKeyRef.current = selectedFieldKeyRef.current
        geometryRef.current = { kind: 'point', point }
        onGeometryChangeRef.current({ kind: 'point', point })
        onStatusChangeRef.current(`Point set at ${pointLabel(point)}.`)
        return
      }
      if (modeRef.current === 'boundary' && !drawingFinishedRef.current) {
        fittedFieldKeyRef.current = selectedFieldKeyRef.current
        const current = geometryRef.current.kind === 'polygon' ? geometryRef.current.points : []
        const points = [...current, point]
        const nextGeometry: FieldGeometry = { kind: 'polygon', points, acres: estimatePolygonAcres(points) }
        geometryRef.current = nextGeometry
        onGeometryChangeRef.current(nextGeometry)
        onStatusChangeRef.current(
          polygonSelfIntersects(points)
            ? 'Boundary edges cross. Switch to edit and move the vertices before intersecting or saving.'
            : points.length < 3
            ? `Boundary draft has ${points.length} point${points.length === 1 ? '' : 's'}.`
            : `Boundary draft has ${points.length} vertices. Choose Finish boundary to edit or save.`,
        )
      }
    })
    let requestTimer: ReturnType<typeof setTimeout> | undefined
    let activeRequest: AbortController | undefined
    let requestVersion = 0
    const loadVisibleRegions = () => {
      if (viewportKey) { const center = map.getCenter(); retainedViewports.set(viewportKey, { center: [center.lat, center.lng], zoom: map.getZoom() }) }
      const version = ++requestVersion
      if (requestTimer) clearTimeout(requestTimer)
      activeRequest?.abort()
      const ids = [...activeLayersRef.current]
      if (!ids.length) {
        setViewportFeatures(null)
        setLayerErrors({})
        setRegionsLoading(false)
        setRegionsZoomRequired(false)
        return
      }
      setRegionsZoomRequired(false)
      setRegionsLoading(true)
      requestTimer = setTimeout(() => {
        const bounds = map.getBounds()
        // Match the server's bounded region-query contract before sending a request.
        if (bounds.getEast() - bounds.getWest() > 12 || bounds.getNorth() - bounds.getSouth() > 12
          || bounds.getWest() < -180 || bounds.getEast() > 180 || bounds.getSouth() < -90 || bounds.getNorth() > 90) {
          setViewportFeatures(null)
          setLayerErrors({})
          setRegionsLoading(false)
          setRegionsZoomRequired(true)
          return
        }
        const bbox = [
          bounds.getWest().toFixed(5),
          bounds.getSouth().toFixed(5),
          bounds.getEast().toFixed(5),
          bounds.getNorth().toFixed(5),
        ].join(',')
        const controller = new AbortController()
        activeRequest = controller
        fetch(`/api/geo/regions?bbox=${encodeURIComponent(bbox)}&layers=${encodeURIComponent(ids.join(','))}`, { signal: controller.signal })
          .then((response) => {
            if (!response.ok) {
              throw new Error(`region layer request failed: ${response.status}`)
            }
            return response.json()
          })
          .then((payload) => {
            if (version === requestVersion && payload.feature_collection?.type === 'FeatureCollection' && Array.isArray(payload.feature_collection.features)) {
              setViewportFeatures(payload.feature_collection)
              const errors: Record<string, string> = {}
              for (const item of [...(payload.errors || []), ...(payload.skipped_layers || [])]) {
                errors[String(item.layer_id || item.id)] = item.status === 'integrity_failed' ? 'Source integrity failed' : item.status === 'not_installed' ? 'Not installed' : item.message || 'Source unavailable'
              }
              setLayerErrors(errors)
            }
          })
          .catch(() => {
            if (version === requestVersion && !controller.signal.aborted) {
              setViewportFeatures({ type: 'FeatureCollection', features: [] })
              setLayerErrors(Object.fromEntries(ids.map(id => [id, 'Source unavailable'])))
            }
          }).finally(() => { if (version === requestVersion) setRegionsLoading(false) })
      }, 220)
    }
    loadRegionsRef.current = loadVisibleRegions
    map.on('moveend', loadVisibleRegions)
    loadVisibleRegions()

    const measureCanvas = () => {
      const shell = containerRef.current?.parentElement
      if (shell) shell.style.setProperty('--map-viewport-height', `${shell.clientHeight}px`)
    }
    measureCanvas()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      measureCanvas()
      map.invalidateSize({ pan: false, debounceMoveend: true })
    })
    if (containerRef.current?.parentElement) observer?.observe(containerRef.current.parentElement)

    return () => {
      map.off('moveend', loadVisibleRegions)
      if (requestTimer) clearTimeout(requestTimer)
      ++requestVersion
      activeRequest?.abort()
      observer?.disconnect()
      // Leaflet may still have a CSS zoom transition queued when the user
      // changes tabs. Stop it before removing the map panes; otherwise the
      // delayed transition-end callback can dereference a removed pane.
      map.stop()
      ;(map as L.Map & { _animatingZoom?: boolean })._animatingZoom = false
      map.remove()
      mapRef.current = null
      drawLayerRef.current = null
      collectionLayerRef.current = null
      collectionFitRef.current = null
      regionLayersRef.current.clear()
      regionStyleTargetsRef.current = []
      basemapLayersRef.current.clear()
      loadRegionsRef.current = () => {}
      fittedFieldKeyRef.current = null
    }
  }, [])

  useEffect(() => {
    const map = mapRef.current
    if (!map) return
    for (const layer of basemapLayersRef.current.values()) {
      if (map.hasLayer(layer)) map.removeLayer(layer)
    }
    setTileError(false)
    if (effectiveStyle === 'simple') return
    let layer = basemapLayersRef.current.get(effectiveStyle)
    if (!layer) {
      const style = BASEMAPS[effectiveStyle]
      layer = L.tileLayer(style.url, { maxZoom: style.maxZoom, attribution: style.attribution })
      basemapLayersRef.current.set(effectiveStyle, layer)
    }
    const failed = () => setTileError(true)
    layer.on('tileerror', failed)
    layer.addTo(map)
    return () => { layer?.off('tileerror', failed) }
  }, [effectiveStyle, retry])

  useEffect(() => {
    const map = mapRef.current
    if (!map) return
    if (mode === 'boundary') map.doubleClickZoom.disable()
    else map.doubleClickZoom.enable()
  }, [mode])

  useEffect(() => {
    const map = mapRef.current
    if (!map || geometry.kind !== 'none' || fieldCollection.length || viewportKey && retainedViewports.has(viewportKey)) {
      return
    }
    const view = scenarioViews[scenarioId] || overviewView
    map.setView(view.center, view.zoom, { animate: true })
  }, [scenarioId])

  useEffect(() => {
    const map = mapRef.current
    if (!map) {
      return
    }
    regionStyleTargetsRef.current = []
    const featuresByLayer = new Map<string, Array<GeoJsonFeatureCollection['features'][number]>>()
    visibleFeatures.features.forEach((feature) => {
      const layerId = String(feature.properties?.layer_id || feature.properties?.system || 'regional_context')
      const entries = featuresByLayer.get(layerId) || []
      entries.push(feature)
      featuresByLayer.set(layerId, entries)
    })
    for (const [layerId, layer] of regionLayersRef.current) {
      if (!featuresByLayer.has(layerId)) {
        map.removeLayer(layer)
        regionLayersRef.current.delete(layerId)
      } else {
        layer.clearLayers()
      }
    }
    featuresByLayer.forEach((features, layerId) => {
      let layer = regionLayersRef.current.get(layerId)
      if (!layer) {
        layer = L.layerGroup().addTo(map)
        regionLayersRef.current.set(layerId, layer)
      }
      features.forEach((feature) => {
        const properties = feature.properties || {}
        const code = String(properties.code || '')
        const selected = selectedCodes.has(code)
        const color = String(properties.fill || properties.stroke || '#65a9d4')
        const geoJsonLayer = L.geoJSON(feature as GeoJSON.Feature, {
          ...mapPaneOption(map, 'regionalPane'),
          interactive: mode === 'inspect',
          style: {
            color,
            fillColor: color,
            fillOpacity: (preferences.opacity / 100) * (selected ? 1 : 0.55),
            opacity: selected ? 0.95 : 0.65,
            weight: selected ? 3 : 2,
            dashArray:
              properties.layer_id === 'epa_l3_us' || properties.layer_id === 'canada_ecozones'
                ? '8 5'
                : undefined,
          },
        })
        if (mode === 'inspect') {
          const system = String(properties.system || 'Regional layer')
          const name = String(properties.name || properties.label || 'Unnamed region')
          const tooltip = document.createElement('span')
          tooltip.textContent = `${name} · ${system}`
          const popup = document.createElement('div')
          popup.className = 'map-feature-popup'
          const heading = document.createElement('strong')
          heading.textContent = name
          const caption = document.createElement('small')
          caption.textContent = `${system}${code ? ` · ${code}` : ''}`
          popup.append(heading, caption)
          const source = safeSourceUrl(String(properties.source_url || ''))
          if (source) {
            const link = document.createElement('a')
            link.href = source; link.target = '_blank'; link.rel = 'noreferrer'; link.textContent = 'View source ↗'
            popup.append(link)
          }
          geoJsonLayer
            .bindTooltip(tooltip, { sticky: true, className: 'regional-layer-tooltip' })
            .bindPopup(popup)
        }
        geoJsonLayer.addTo(layer)
        regionStyleTargetsRef.current.push({ layer: geoJsonLayer, selected })
      })
    })
  }, [mode, selectedCodes, visibleFeatures])

  useEffect(() => {
    for (const { layer, selected } of regionStyleTargetsRef.current) {
      layer.setStyle({ fillOpacity: (preferences.opacity / 100) * (selected ? 1 : 0.55) })
    }
  }, [preferences.opacity])

  const finishBoundaryRef = useRef<() => void>(() => {})

  useEffect(() => {
    const layer = drawLayerRef.current
    const map = mapRef.current
    if (!layer) {
      return
    }
    layer.clearLayers()
    if (geometry.kind === 'none') {
      return
    }
    const fieldsPane = mapPaneOption(map, 'fieldsPane')
    const editPane = mapPaneOption(map, 'editPane')
    const strokeColor = effectiveStyle === 'satellite' ? '#ffe07a' : '#235447'
    const fillColor = effectiveStyle === 'satellite' ? '#f1c84b' : '#6b9b73'

    if (geometry.kind === 'point') {
      const fieldTooltip = document.createElement('span')
      fieldTooltip.textContent = fieldLabel || 'Field point'
      if (mode === 'point') {
        const pinLabel = 'Field location pin'
        const pinMarker = L.marker(toLatLng(geometry.point), {
          ...editPane,
          draggable: true,
          title: pinLabel,
          icon: L.divIcon({
            className: 'field-vertex-icon is-first',
            html: '<span aria-hidden="true"></span>',
            iconSize: [20, 20],
            iconAnchor: [10, 10],
          }),
        })
        applyMarkerAccessibility(pinMarker, pinLabel)
        pinMarker.bindTooltip(fieldTooltip, { permanent: false })
        pinMarker.addTo(layer)
        pinMarker.on('dragend', () => {
          const nextLatLng = pinMarker.getLatLng()
          const nextPoint = { lat: nextLatLng.lat, lon: nextLatLng.lng }
          geometryRef.current = { kind: 'point', point: nextPoint }
          onGeometryChangeRef.current({ kind: 'point', point: nextPoint })
          onStatusChangeRef.current(`Point moved to ${pointLabel(nextPoint)}.`)
        })
      } else {
        L.circleMarker(toLatLng(geometry.point), {
          ...fieldsPane,
          radius: 8,
          color: '#fff7d0',
          fillColor: '#cf402f',
          fillOpacity: 1,
          weight: 3,
        })
          .bindTooltip(fieldTooltip, { permanent: false })
          .addTo(layer)
      }
      return
    }

    const rings = editableBoundaryRings(geometry)
    const totalVertices = rings.reduce((sum, ring) => sum + ring.points.length, 0)
    const canEditVertices = mode === 'edit' && totalVertices <= MAX_INTERACTIVE_EDIT_VERTICES
    let polygonPreview: L.Polygon | null = null
    let polylinePreview: L.Polyline | null = null
    let geoJsonPreviewLayer: L.LayerGroup | null = null

    if (geometry.kind === 'geojson') {
      const hasHoles = rings.some(ring => ring.isHole)
      const isMultipart = geometry.geojson.type === 'MultiPolygon'
      const areaLabel = `${estimateCompleteBoundaryAcres(geometry.geojson).toLocaleString(undefined, { maximumFractionDigits: 1 })} ac · ${isMultipart ? 'multipart boundary' : hasHoles ? 'boundary with holes' : 'boundary estimate'}`
      geoJsonPreviewLayer = L.layerGroup().addTo(layer)
      const geoLayer = L.geoJSON(geometry.geojson as GeoJSON.Geometry, {
        ...fieldsPane,
        interactive: !canEditVertices,
        style: { color: strokeColor, fillColor, weight: 3, fillOpacity: 0.24 },
      })
      if (!canEditVertices) geoLayer.bindTooltip(areaLabel, { sticky: true })
      geoLayer.addTo(geoJsonPreviewLayer)
    } else {
      const latLngs = geometry.points.map(toLatLng)
      if (latLngs.length > 1) {
        polylinePreview = L.polyline(latLngs, {
          ...fieldsPane,
          interactive: false,
          color: strokeColor,
          opacity: 0.98,
          weight: 3,
        }).addTo(layer)
      }
      if (latLngs.length > 2) {
        polygonPreview = L.polygon(latLngs, {
          ...fieldsPane,
          interactive: !canEditVertices,
          color: strokeColor,
          fillColor,
          fillOpacity: 0.28,
          weight: 3,
        })
        if (!canEditVertices) {
          polygonPreview.bindTooltip(`${estimatePolygonAcres(geometry.points).toLocaleString(undefined, { maximumFractionDigits: 1 })} ac · boundary estimate`, { sticky: true })
        }
        polygonPreview.addTo(layer)
      }
    }

    if (mode === 'inspect') return

    if (mode === 'boundary' && geometry.kind === 'polygon') {
      geometry.points.forEach((point, index) => {
        const isClosableFirst = index === 0 && geometry.points.length >= 3 && !drawingFinishedRef.current
        const cornerLabel = isClosableFirst ? 'Boundary corner 1 (click to close boundary)' : `Boundary corner ${index + 1}`
        const marker = L.marker(toLatLng(point), {
          ...editPane,
          draggable: false,
          title: cornerLabel,
          icon: L.divIcon({
            className: isClosableFirst ? 'field-vertex-icon is-first' : 'field-vertex-icon',
            html: '<span aria-hidden="true"></span>',
            iconSize: [20, 20],
            iconAnchor: [10, 10],
          }),
        })
        applyMarkerAccessibility(marker, cornerLabel)
        if (isClosableFirst) {
          marker.bindTooltip('Click to close boundary', { direction: 'top' })
          marker.on('click', (event?: L.LeafletMouseEvent) => {
            if (event?.originalEvent) L.DomEvent.stopPropagation(event.originalEvent)
            finishBoundaryRef.current()
          })
        }
        marker.addTo(layer)
      })
      return
    }

    if (!canEditVertices) return

    const updateLivePreview = (partIndex: number, ringIndex: number, nextPoints: FieldPoint[]) => {
      if (geometry.kind === 'polygon') {
        const nextLatLngs = nextPoints.map(toLatLng)
        if (polygonPreview && typeof polygonPreview.setLatLngs === 'function') polygonPreview.setLatLngs(nextLatLngs)
        if (polylinePreview && typeof polylinePreview.setLatLngs === 'function') polylinePreview.setLatLngs(nextLatLngs)
      } else if (geoJsonPreviewLayer) {
        const preview = updateBoundaryRing(geometry, partIndex, ringIndex, nextPoints)
        if (preview.kind === 'geojson') {
          geoJsonPreviewLayer.clearLayers()
          L.geoJSON(preview.geojson as GeoJSON.Geometry, {
            ...fieldsPane,
            interactive: false,
            style: { color: strokeColor, fillColor, weight: 3, fillOpacity: 0.24 },
          }).addTo(geoJsonPreviewLayer)
        }
      }
    }

    // 1. Render clickable edge hit-targets first so midpoint & corner handles stack above them.
    rings.forEach(ring => {
      if (ring.points.length < 3) return
      ring.points.forEach((point, index) => {
        const nextPoint = ring.points[(index + 1) % ring.points.length]
        const edgeLine = L.polyline([toLatLng(point), toLatLng(nextPoint)], {
          ...editPane,
          color: 'transparent',
          opacity: 0,
          weight: 14,
          interactive: true,
          className: 'field-edge-hit-target',
        })
        edgeLine.on('click', (event: L.LeafletMouseEvent) => {
          if (event.originalEvent) {
            if (event.originalEvent.detail > 1) return
            L.DomEvent.stopPropagation(event.originalEvent)
          }
          const clickedPoint: FieldPoint = { lat: event.latlng.lat, lon: event.latlng.lng }
          const nextPoints = [
            ...ring.points.slice(0, index + 1),
            clickedPoint,
            ...ring.points.slice(index + 1),
          ]
          const nextGeometry = updateBoundaryRing(geometry, ring.partIndex, ring.ringIndex, nextPoints)
          geometryRef.current = nextGeometry
          onGeometryChangeRef.current(nextGeometry)
          onStatusChangeRef.current(
            polygonSelfIntersects(nextPoints)
              ? 'Boundary edges cross. Keep editing before intersecting or saving.'
              : `Added corner ${index + 2} on edge. Drag to refine.`,
          )
        })
        edgeLine.addTo(layer)
      })
    })

    // 2. Render directly draggable midpoint handles next so corner handles stack above them.
    rings.forEach(ring => {
      if (ring.points.length < 3) return
      ring.points.forEach((point, index) => {
        const nextPoint = ring.points[(index + 1) % ring.points.length]
        const midpoint: FieldPoint = {
          lat: (point.lat + nextPoint.lat) / 2,
          lon: (point.lon + nextPoint.lon) / 2,
        }
        const midpointLabel = `Add corner between corner ${index + 1} and corner ${((index + 1) % ring.points.length) + 1}`
        const midMarker = L.marker(toLatLng(midpoint), {
          ...editPane,
          draggable: true,
          title: midpointLabel,
          icon: L.divIcon({
            className: 'field-midpoint-icon',
            html: '<span aria-hidden="true"></span>',
            iconSize: [18, 18],
            iconAnchor: [9, 9],
          }),
        })
        applyMarkerAccessibility(midMarker, midpointLabel)
        let draggedMidpoint = false
        midMarker.bindTooltip('Drag or click to add corner', { direction: 'top' })
        midMarker.on('dragstart', () => {
          draggedMidpoint = true
          if (typeof midMarker.closeTooltip === 'function') midMarker.closeTooltip()
        })
        midMarker.on('drag', () => {
          const nextLatLng = midMarker.getLatLng()
          const inserted: FieldPoint = { lat: nextLatLng.lat, lon: nextLatLng.lng }
          const nextPoints = [
            ...ring.points.slice(0, index + 1),
            inserted,
            ...ring.points.slice(index + 1),
          ]
          updateLivePreview(ring.partIndex, ring.ringIndex, nextPoints)
        })
        midMarker.on('dragend', () => {
          const nextLatLng = midMarker.getLatLng()
          const inserted: FieldPoint = { lat: nextLatLng.lat, lon: nextLatLng.lng }
          const nextPoints = [
            ...ring.points.slice(0, index + 1),
            inserted,
            ...ring.points.slice(index + 1),
          ]
          const nextGeometry = updateBoundaryRing(geometry, ring.partIndex, ring.ringIndex, nextPoints)
          geometryRef.current = nextGeometry
          onGeometryChangeRef.current(nextGeometry)
          onStatusChangeRef.current(
            polygonSelfIntersects(nextPoints)
              ? 'Boundary edges cross. Keep editing before intersecting or saving.'
              : `Added corner ${index + 2}.`,
          )
        })
        midMarker.on('click', (event?: L.LeafletMouseEvent) => {
          if (event?.originalEvent) L.DomEvent.stopPropagation(event.originalEvent)
          if (draggedMidpoint) {
            draggedMidpoint = false
            return
          }
          const nextPoints = [
            ...ring.points.slice(0, index + 1),
            midpoint,
            ...ring.points.slice(index + 1),
          ]
          const nextGeometry = updateBoundaryRing(geometry, ring.partIndex, ring.ringIndex, nextPoints)
          geometryRef.current = nextGeometry
          onGeometryChangeRef.current(nextGeometry)
          onStatusChangeRef.current(`Added corner ${index + 2}. Drag to refine.`)
        })
        midMarker.addTo(layer)
      })
    })

    // 3. Render corner vertex handles on top.
    rings.forEach(ring => {
      ring.points.forEach((point, index) => {
        const vertexLabel = `${ring.isHole ? 'Hole corner' : 'Boundary corner'} ${index + 1} (drag to move, right-click or Shift-click to remove)`
        const marker = L.marker(toLatLng(point), {
          ...editPane,
          draggable: true,
          title: vertexLabel,
          icon: L.divIcon({
            className: ring.isHole ? 'field-vertex-icon is-hole' : 'field-vertex-icon',
            html: '<span aria-hidden="true"></span>',
            iconSize: [20, 20],
            iconAnchor: [10, 10],
          }),
        })
        applyMarkerAccessibility(marker, vertexLabel)
        marker.addTo(layer)
        marker.on('drag', () => {
          const nextLatLng = marker.getLatLng()
          const nextPoints = ring.points.map((candidate, candidateIndex) =>
            candidateIndex === index ? { lat: nextLatLng.lat, lon: nextLatLng.lng } : candidate,
          )
          updateLivePreview(ring.partIndex, ring.ringIndex, nextPoints)
        })
        marker.on('dragend', () => {
          const nextLatLng = marker.getLatLng()
          const nextPoints = ring.points.map((candidate, candidateIndex) =>
            candidateIndex === index ? { lat: nextLatLng.lat, lon: nextLatLng.lng } : candidate,
          )
          const nextGeometry = updateBoundaryRing(geometry, ring.partIndex, ring.ringIndex, nextPoints)
          geometryRef.current = nextGeometry
          onGeometryChangeRef.current(nextGeometry)
          onStatusChangeRef.current(
            polygonSelfIntersects(nextPoints)
              ? 'Boundary edges cross. Keep editing before intersecting or saving.'
              : `Updated vertex ${index + 1}.`,
          )
        })
        const removeVertex = (event?: L.LeafletMouseEvent) => {
          if (event?.originalEvent) {
            event.originalEvent.preventDefault()
            L.DomEvent.stopPropagation(event.originalEvent)
          }
          if (ring.points.length <= 3) {
            onStatusChangeRef.current('A boundary ring needs at least three corners.')
            return
          }
          const nextPoints = ring.points.filter((_, candidateIndex) => candidateIndex !== index)
          const nextGeometry = updateBoundaryRing(geometry, ring.partIndex, ring.ringIndex, nextPoints)
          geometryRef.current = nextGeometry
          onGeometryChangeRef.current(nextGeometry)
          onStatusChangeRef.current(
            polygonSelfIntersects(nextPoints)
              ? 'Removed corner, but boundary edges now cross. Adjust corners before saving.'
              : `Removed vertex ${index + 1}. ${nextPoints.length} remain.`,
          )
        }
        marker.on('contextmenu', removeVertex)
        marker.on('click', (event?: L.LeafletMouseEvent) => {
          if (event?.originalEvent?.shiftKey) removeVertex(event)
        })
      })
    })
  }, [fieldLabel, geometry, mode, effectiveStyle, drawingFinished])

  const fitAllFields = () => {
    const map = mapRef.current
    if (!map) return
    const positions = fieldCollection.flatMap(field => field.geometry.kind === 'point' ? [field.geometry.point] : boundaryPoints(field.geometry))
    if (!positions.length) return
    const bounds = L.latLngBounds(positions.map(toLatLng))
    if (bounds.isValid()) map.fitBounds(bounds.pad(0.15), { animate: false, maxZoom: collectionMaxZoom, padding: [28, 28] })
  }

  useEffect(() => {
    const layer = collectionLayerRef.current
    const map = mapRef.current
    if (!layer) return
    layer.clearLayers()
    const fieldsPane = mapPaneOption(map, 'fieldsPane')
    const unselectedColor = effectiveStyle === 'satellite' ? '#bbd7bd' : '#436d57'
    const selectedColor = effectiveStyle === 'satellite' ? '#ffdf77' : '#235447'
    for (const field of fieldCollection) {
      // Avoid double-rendering the active field (drawLayerRef owns it when located or editing).
      if (field.id === fieldKey && (geometry.kind !== 'none' || mode !== 'inspect')) continue
      const value = fieldGeometryGeoJson(field.geometry)
      if (!value) continue
      const labelTooltip = document.createElement('span')
      labelTooltip.textContent = field.name
      L.geoJSON(value as GeoJSON.Geometry, {
        ...fieldsPane,
        style: { color: field.id === fieldKey ? selectedColor : unselectedColor, weight: field.id === fieldKey ? 3 : 2, fillOpacity: field.id === fieldKey ? 0.22 : 0.08 },
        pointToLayer: (_feature, point) => L.circleMarker(point, { ...fieldsPane, radius: 7, color: field.id === fieldKey ? selectedColor : unselectedColor, fillOpacity: 0.8 }),
      })
        .bindTooltip(labelTooltip, { sticky: true })
        .on('click', () => selectFieldRef.current?.(field.id))
        .addTo(layer)
    }
    if (geometryRef.current.kind !== 'none' || mode !== 'inspect') {
      collectionFitRef.current = null
    } else if (collectionKey && collectionFitRef.current !== collectionKey && fieldCollection.length) {
      collectionFitRef.current = collectionKey
      fitAllFields()
    }
  }, [fieldCollection, fieldKey, collectionKey, collectionMaxZoom, geometry.kind, effectiveStyle, mode])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !analyticalOverlay) return
    const layer = L.imageOverlay(analyticalOverlay.url, analyticalOverlay.bounds, {
      ...mapPaneOption(map, 'imageryPane'),
      opacity: analyticalOverlay.opacity,
      interactive: false,
      zIndex: 350,
    }).addTo(map)
    return () => { layer.remove() }
  }, [analyticalOverlay])

  const fitField = () => {
    const map = mapRef.current
    const field = geometryRef.current
    if (!map || field.kind === 'none') return
    if (field.kind === 'point') {
      map.setView(toLatLng(field.point), Math.max(map.getZoom(), 14), { animate: false })
      return
    }
    const positions = boundaryPoints(field)
    if (positions.length === 1) {
      map.setView(toLatLng(positions[0]), Math.max(map.getZoom(), 14), { animate: false })
      return
    }
    const bounds = L.latLngBounds(positions.map(toLatLng))
    if (bounds.isValid()) {
      map.fitBounds(bounds.pad(0.35), { animate: false, maxZoom: 16, padding: [28, 28] })
    }
  }

  useEffect(() => {
    const key = fieldKey ?? scenarioId
    if (geometry.kind === 'none') {
      if (fittedFieldKeyRef.current !== key) fittedFieldKeyRef.current = null
      return
    }
    if (fittedFieldKeyRef.current === key && lastFocusRequestRef.current === focusRequest) return
    fittedFieldKeyRef.current = key
    lastFocusRequestRef.current = focusRequest
    fitField()
    // Geometry edits must not recenter the map. A new field identity may.
  }, [fieldKey, scenarioId, geometry.kind, focusRequest])

  const undoLastVertex = () => {
    const field = geometryRef.current
    if (mode !== 'boundary' || drawingFinishedRef.current || field.kind !== 'polygon' || field.points.length === 0) return
    const points = field.points.slice(0, -1)
    const nextGeometry: FieldGeometry = points.length
      ? { kind: 'polygon', points, acres: estimatePolygonAcres(points) }
      : { kind: 'none' }
    geometryRef.current = nextGeometry
    onGeometryChange(nextGeometry)
    onStatusChange(points.length ? `Removed last vertex. ${points.length} remain.` : 'Boundary draft cleared.')
  }

  const finishBoundary = () => {
    if (mode !== 'boundary' || drawingFinishedRef.current) return
    const issue = fieldGeometryIssue(geometryRef.current)
    if (issue) {
      onStatusChange(issue)
      return
    }
    drawingFinishedRef.current = true
    setDrawingFinished(true)
    onStatusChange('Boundary complete. Review the shape, then save the field edits.')
    onFinishBoundary?.()
  }
  finishBoundaryRef.current = finishBoundary

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const menu = event.target instanceof Element ? event.target.closest<HTMLDetailsElement>('details.map-presentation[open]') : null
    if (event.key === 'Escape' && menu) {
      event.preventDefault(); event.stopPropagation(); menu.open = false; menu.querySelector<HTMLElement>('summary')?.focus(); return
    }
    if (menu) return
    const isFormTarget = event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement
    if (!isFormTarget && mode !== 'inspect' && (event.metaKey || event.ctrlKey)) {
      const key = event.key.toLowerCase()
      if (key === 'z' && !event.shiftKey && onUndo && canUndo) {
        event.preventDefault()
        onUndo()
        return
      }
      if (((key === 'z' && event.shiftKey) || key === 'y') && onRedo && canRedo) {
        event.preventDefault()
        onRedo()
        return
      }
    }
    if (event.key === 'Escape' && mode !== 'inspect' && onCancelDrawing) {
      event.preventDefault()
      onCancelDrawing()
    } else if (event.key === 'Backspace' && mode === 'boundary' && !isFormTarget) {
      event.preventDefault()
      undoLastVertex()
    }
  }

  const editVertexCount = editableBoundaryRings(geometry).reduce((sum, ring) => sum + ring.points.length, 0)

  return (
    <div className={`leaflet-map-shell basemap-${effectiveStyle} ${mode !== 'inspect' ? 'is-editing' : ''}`} onKeyDown={handleKeyDown}>
      <div ref={containerRef} className="leaflet-map" tabIndex={0} role="application" aria-label={allowNetwork ? `Field map with ${BASEMAPS[effectiveStyle].label.toLowerCase()} style and regional overlays` : 'Offline field map with regional overlays'} />
      <MapPresentationControls preferences={preferences} onChange={updatePreferences} layers={catalog} allowNetwork={allowNetwork} catalogStatus={catalogStatus} layerErrors={layerErrors} visibleCounts={visibleCounts} loading={regionsLoading} zoomRequired={regionsZoomRequired} tileError={tileError} showContextLayers={showContextLayers} onManageDataPacks={onManageDataPacks} onRetry={() => { setRetry(value => value + 1); loadRegionsRef.current() }} />
      {!allowNetwork ? <div className="leaflet-offline-label" title="Offline map: enter coordinates or import a boundary for precise placement.">Offline map</div> : null}
      {fieldCollection.length ? <button type="button" className="leaflet-fit-farm" onClick={fitAllFields}>Fit farm</button> : null}
      {geometry.kind !== 'none' ? <button type="button" className="leaflet-fit-field" onClick={fitField}>Fit field</button> : null}
      {mode === 'inspect' ? null : (
        <div className="leaflet-mode-hint">
          {mode === 'point'
            ? geometry.kind === 'point'
              ? 'Click the map or drag the pin to adjust the location.'
              : 'Click the field location. This marks a point, not a boundary.'
            : mode === 'boundary'
              ? drawingFinished
                ? 'Boundary complete. Review and save the field edits.'
                : 'Click around the field edge. Click the first corner or Finish after at least three corners.'
              : geometry.kind === 'point'
                ? 'Legacy point location. Draw or import a polygon boundary to replace it.'
                : editVertexCount > MAX_INTERACTIVE_EDIT_VERTICES
                  ? 'Detailed imported boundary (>400 vertices). Edit coordinates with keyboard or import a replacement boundary.'
                  : 'Drag corners to reshape · drag midpoints or click an edge to add · right-click or Shift-click a corner to delete.'}
          {mode === 'boundary' && !drawingFinished ? (
            <span className="leaflet-drawing-actions">
              {!hideUndoRedoActions ? <button type="button" aria-label="Undo corner" onClick={undoLastVertex} disabled={geometry.kind !== 'polygon' || geometry.points.length === 0}>Undo</button> : null}
              <button type="button" aria-label="Finish boundary" onClick={finishBoundary} disabled={geometry.kind !== 'polygon' || geometry.points.length < 3}>Finish</button>
            </span>
          ) : null}
          {!hideUndoRedoActions && mode === 'edit' && (onUndo || onRedo) ? (
            <span className="leaflet-drawing-actions">
              {onUndo ? <button type="button" aria-label="Undo boundary edit" onClick={onUndo} disabled={!canUndo}>Undo</button> : null}
              {onRedo ? <button type="button" aria-label="Redo boundary edit" onClick={onRedo} disabled={!canRedo}>Redo</button> : null}
            </span>
          ) : null}
          {onCancelDrawing && !hideCancelAction ? <button type="button" aria-label="Cancel drawing" onClick={onCancelDrawing}>Cancel</button> : null}
        </div>
      )}
    </div>
  )
}
