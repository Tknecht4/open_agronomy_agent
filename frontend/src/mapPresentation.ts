export type BasemapStyle = 'satellite' | 'streets' | 'simple'
export type MapLayerChoice = {
  id: string; label: string; system: string; source_url: string; color: string
  source_mode: string; available_in_current_mode: boolean; installation_status: string; boundary?: string
}
export type MapPreferences = { style: BasemapStyle; layers: string[]; opacity: number }
export const MAP_PREFERENCES_KEY = 'open-agronomy-agent.map-presentation.v1'
export const MAP_PREFERENCES_CHANGED_EVENT = 'open-agronomy-agent:map-preferences-changed'
export const MAP_CATALOG_CHANGED_EVENT = 'open-agronomy:map-catalog-changed'
export const DEFAULT_MAP_LAYERS: string[] = []
const LEGACY_DEFAULT_MAP_LAYERS = new Set(['canada_ecozones', 'nrcs_mlra', 'epa_l3_us'])
const MAP_PREFERENCES_VERSION = 3
export const BASEMAPS = {
  satellite: { label: 'Satellite', description: 'See field edges and land cover.',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: 'Source: Esri, Vantor, Earthstar Geographics, and the GIS User Community', maxZoom: 19 },
  streets: { label: 'Streets', description: 'Find roads, places, and access.',
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors', maxZoom: 19 },
  simple: { label: 'Simple', description: 'Focus on the boundary and mapped layers.', url: '', attribution: '', maxZoom: 19 },
} as const

export function normalizeMapPreferences(value: Partial<MapPreferences> | null | undefined): MapPreferences {
  const defaults: MapPreferences = { style: 'satellite', layers: DEFAULT_MAP_LAYERS, opacity: 35 }
  if (!value || typeof value !== 'object') return defaults
  const layers = Array.isArray(value.layers)
    ? [...new Set<string>(value.layers.filter((id: unknown) => typeof id === 'string' && /^[a-z0-9_]+$/.test(id)))].slice(0, 4)
    : defaults.layers
  return {
    style: value.style && ['satellite', 'streets', 'simple'].includes(value.style) ? value.style : defaults.style,
    layers,
    opacity: typeof value.opacity === 'number' && Number.isFinite(value.opacity) ? Math.max(10, Math.min(70, value.opacity)) : defaults.opacity,
  }
}

export function mapPreferencesEqual(left: MapPreferences, right: MapPreferences): boolean {
  return left.style === right.style
    && left.opacity === right.opacity
    && left.layers.length === right.layers.length
    && left.layers.every((id, index) => id === right.layers[index])
}

export function readMapPreferences(): MapPreferences {
  const defaults: MapPreferences = { style: 'satellite', layers: DEFAULT_MAP_LAYERS, opacity: 35 }
  try {
    const raw = localStorage.getItem(MAP_PREFERENCES_KEY)
    const value = JSON.parse(raw || 'null')
    if (!value || typeof value !== 'object') return defaults
    const normalized = normalizeMapPreferences(value)
    // Clear any v1 legacy auto-enabled remote defaults (all or partial subset),
    // while retaining explicit selections made under layerSelectionVersion >= 2.
    const hasLegacyDefaults = value.layerSelectionVersion === undefined
      && normalized.layers.length > 0
      && normalized.layers.every(id => LEGACY_DEFAULT_MAP_LAYERS.has(id))
    return hasLegacyDefaults ? { ...normalized, layers: DEFAULT_MAP_LAYERS } : normalized
  } catch { return defaults }
}

export function saveMapPreferences(value: MapPreferences) {
  const normalized = normalizeMapPreferences(value)
  const serialized = JSON.stringify({ ...normalized, layerSelectionVersion: MAP_PREFERENCES_VERSION })
  try {
    if (localStorage.getItem(MAP_PREFERENCES_KEY) === serialized) return
    localStorage.setItem(MAP_PREFERENCES_KEY, serialized)
  } catch { /* View controls still work without browser storage. */ }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent<MapPreferences>(MAP_PREFERENCES_CHANGED_EVENT, { detail: normalized }))
  }
}

export function subscribeMapPreferences(listener: (preferences: MapPreferences) => void): () => void {
  if (typeof window === 'undefined') return () => {}
  const onLocal = (event: Event) => {
    const detail = (event as CustomEvent<MapPreferences>).detail
    listener(detail ? normalizeMapPreferences(detail) : readMapPreferences())
  }
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === MAP_PREFERENCES_KEY) listener(readMapPreferences())
  }
  window.addEventListener(MAP_PREFERENCES_CHANGED_EVENT, onLocal)
  window.addEventListener('storage', onStorage)
  return () => {
    window.removeEventListener(MAP_PREFERENCES_CHANGED_EVENT, onLocal)
    window.removeEventListener('storage', onStorage)
  }
}

export function subscribeMapCatalogChanged(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => {}
  window.addEventListener(MAP_CATALOG_CHANGED_EVENT, listener)
  return () => {
    window.removeEventListener(MAP_CATALOG_CHANGED_EVENT, listener)
  }
}

const mapLayerNames = new Map([
  ['ab_detailed_soil', 'Alberta soils'],
  ['sk_detailed_soil', 'Saskatchewan soils'],
  ['mb_detailed_soil', 'Manitoba soils'],
  ['ca_aafc_terrestrial_ecoregions_v2_2', 'Canada ecoregions'],
  ['ca_statcan_2021_census_agricultural_regions', 'Agricultural regions'],
  ['ca_statcan_2021_provinces_territories', 'Province boundaries'],
  ['canada_ecozones', 'Canada ecozones'],
  ['nrcs_mlra', 'US land resource areas'],
  ['epa_l3_us', 'US ecoregions'],
])
const layerOrder = [...mapLayerNames.keys()]

export const isBuiltInMapLayer = (id: unknown) => typeof id === 'string' && mapLayerNames.has(id)
export function mapLayerLabel(layer: Pick<MapLayerChoice, 'id' | 'label'>): string {
  return mapLayerNames.get(layer.id) || layer.label
}

/** Sort soil layers ahead of coarse context and hide overlapping remote ecozones when local ecoregions are installed. */
export function curatedMapLayers(layers: MapLayerChoice[], allowNetwork: boolean): MapLayerChoice[] {
  const localEcoregionsReady = layers.some(
    layer => layer.id === 'ca_aafc_terrestrial_ecoregions_v2_2' && layer.available_in_current_mode,
  )
  return layers
    .filter(layer => !(localEcoregionsReady && layer.id === 'canada_ecozones'))
    .slice()
    .sort((left, right) => {
      const leftReady = left.available_in_current_mode && (allowNetwork || left.source_mode === 'local_sqlite') ? 0 : 1
      const rightReady = right.available_in_current_mode && (allowNetwork || right.source_mode === 'local_sqlite') ? 0 : 1
      if (leftReady !== rightReady) return leftReady - rightReady
      const leftRank = layerOrder.indexOf(left.id)
      const rightRank = layerOrder.indexOf(right.id)
      return (leftRank === -1 ? 999 : leftRank) - (rightRank === -1 ? 999 : rightRank)
    })
}

export const safeSourceUrl = (value?: string) => value && /^https?:\/\//i.test(value) ? value : undefined
