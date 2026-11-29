import type { MouseEvent } from 'react'
import { Layers3, Info, RotateCcw } from 'lucide-react'
import { BASEMAPS, DEFAULT_MAP_LAYERS, curatedMapLayers, mapLayerLabel, safeSourceUrl, type BasemapStyle, type MapLayerChoice, type MapPreferences } from './mapPresentation'

export function MapPresentationControls({ preferences, onChange, layers, allowNetwork, catalogStatus, layerErrors, visibleCounts, loading, zoomRequired = false, tileError, onRetry, showContextLayers = true, onManageDataPacks }: {
  preferences: MapPreferences; onChange: (value: MapPreferences) => void; layers: MapLayerChoice[]
  allowNetwork: boolean; catalogStatus: 'loading' | 'ready' | 'error'; layerErrors: Record<string, string>
  visibleCounts: Record<string, number>; loading: boolean; zoomRequired?: boolean; tileError: boolean; onRetry: () => void
  showContextLayers?: boolean; onManageDataPacks?: () => void
}) {
  const curated = curatedMapLayers(layers, allowNetwork)
  const usable = (layer: MapLayerChoice) => layer.available_in_current_mode && (allowNetwork || layer.source_mode === 'local_sqlite')
  const available = curated.filter(usable)
  const unavailable = curated.filter(layer => !usable(layer))
  const notInstalledCount = unavailable.filter(layer => layer.installation_status === 'not_installed').length
  const activeSelected = preferences.layers.filter(id => available.some(layer => layer.id === id))
  const toggleLayer = (id: string) => onChange({ ...preferences, layers: activeSelected.includes(id)
    ? activeSelected.filter(item => item !== id) : [...activeSelected, id].slice(0, 4) })
  const reset = () => onChange(showContextLayers
    ? { style: 'satellite', layers: DEFAULT_MAP_LAYERS, opacity: 35 }
    : { ...preferences, style: 'satellite' })
  const handleManageDataPacks = (event: MouseEvent<HTMLButtonElement>) => {
    const menu = event.currentTarget.closest<HTMLDetailsElement>('details.map-presentation')
    if (menu) menu.open = false
    if (onManageDataPacks) onManageDataPacks()
    else window.location.hash = '#sources?tab=packs'
  }
  return <details className="map-presentation" data-workspace-menu>
    <summary aria-label={showContextLayers ? 'Map appearance and layers' : 'Map display style'} title={showContextLayers ? 'Choose a basemap and mapped context' : 'Choose a basemap style'}>
      <Layers3 size={17} /><span>{showContextLayers ? 'Map & layers' : 'Map style'}</span>
    </summary>
    <aside className="map-presentation-panel" aria-label="Map appearance">
      <header><strong>Map display</strong><button type="button" className="map-small-action" title="Reset map display preferences" aria-label="Reset map display" onClick={reset}><RotateCcw size={15} /></button></header>
      <div className="basemap-options" role="group" aria-label="Map style">
        {(Object.keys(BASEMAPS) as BasemapStyle[]).map(id => <button type="button" key={id} aria-pressed={(allowNetwork ? preferences.style : 'simple') === id} disabled={!allowNetwork && id !== 'simple'}
          title={!allowNetwork && id !== 'simple' ? 'Available in connected mode' : BASEMAPS[id].description} onClick={() => onChange({ ...preferences, style: id })}>
          <span className={`basemap-preview ${id}`} aria-hidden="true"><i /></span><span>{BASEMAPS[id].label}</span>
        </button>)}
      </div>
      {tileError ? <p className="map-control-notice" role="status">Basemap tiles unavailable. Try Simple or retry.</p> : null}
      {!allowNetwork ? <p className="map-control-note">Offline · boundary and installed layers only.</p> : null}
      {showContextLayers ? <>
        <div className="map-layer-heading"><strong>Mapped context</strong><span title="Show up to four layers."><Info size={14} aria-label="Up to four context layers" /></span></div>
        {catalogStatus === 'loading' ? <p role="status">Loading layers…</p> : catalogStatus === 'error' ? <p role="status">Layer list unavailable.</p> : null}
        <div className="map-layer-choices">
          {available.map(layer => <div className="map-layer-option" key={layer.id}>
            <label><input type="checkbox" checked={preferences.layers.includes(layer.id)} disabled={!preferences.layers.includes(layer.id) && activeSelected.length >= 4}
              onChange={() => toggleLayer(layer.id)} /><i style={{ background: layer.color }} aria-hidden="true" /><span>{mapLayerLabel(layer)}</span></label>
            <details className="map-layer-source"><summary aria-label={`About ${mapLayerLabel(layer)}`} title={`About ${mapLayerLabel(layer)}`}><Info size={14} /></summary>
              <div><strong>{layer.label}</strong>{layer.boundary ? <details><summary>Layer details</summary><p>{layer.boundary}</p></details> : null}{safeSourceUrl(layer.source_url) ? <a href={layer.source_url} target="_blank" rel="noreferrer">Source ↗</a> : null}</div>
            </details>
            {preferences.layers.includes(layer.id) ? <small className={layerErrors[layer.id] ? 'map-layer-error' : ''}>{layerErrors[layer.id] ? layerErrors[layer.id] : zoomRequired ? 'Zoom in for detailed context' : loading ? 'Loading…' : (visibleCounts[layer.id] || 0) > 0 ? `${visibleCounts[layer.id]} in view` : 'No match in view'}</small> : null}
          </div>)}
        </div>
        {notInstalledCount > 0 ? (
          <div className="map-install-packs-cta">
            <button type="button" className="map-install-packs-button" onClick={handleManageDataPacks}>
              Install map data packs →
            </button>
          </div>
        ) : null}
        {unavailable.length ? <details className="map-unavailable-layers"><summary>{unavailable.length} other layers</summary><ul>{unavailable.map(layer => <li key={layer.id}><span>{mapLayerLabel(layer)}</span><small>{layer.installation_status === 'integrity_failed' ? 'Source integrity failed · repair installation' : layer.installation_status === 'not_installed' ? 'Not installed' : !allowNetwork && layer.source_mode !== 'local_sqlite' ? 'Offline · connection required' : 'Source unavailable'}</small></li>)}</ul></details> : null}
        {activeSelected.length ? <label className="map-opacity">Layer shading <input type="range" min="10" max="70" value={preferences.opacity} onChange={event => onChange({ ...preferences, opacity: Number(event.target.value) })} /></label> : null}
        <footer><span>Context, not field measurements.</span><button type="button" className="map-small-action" onClick={onRetry}>Retry sources</button></footer>
      </> : null}
    </aside>
  </details>
}
