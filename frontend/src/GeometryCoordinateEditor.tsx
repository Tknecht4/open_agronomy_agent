import { useEffect, useRef, useState } from 'react'
import { completeBoundaryGeometry, estimatePolygonAcres, validFieldPoint, type FieldGeometry } from './fieldGeometry'

const decimalCoordinate = (raw: string): number | null => {
  const text = raw.trim()
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(text)) return null
  const value = Number(text)
  return Number.isFinite(value) ? value : null
}

/** Keyboard path to the same draft boundary geometry used by the map, with optional standalone undo. */
export function GeometryCoordinateEditor({
  geometry,
  onChange,
  externalHistory = false,
  inWizard = false,
}: {
  geometry: FieldGeometry
  onChange: (value: FieldGeometry) => void
  externalHistory?: boolean
  inWizard?: boolean
}) {
  const [part, setPart] = useState(0), [ring, setRing] = useState(0), [vertex, setVertex] = useState(0)
  const [lat, setLat] = useState(''), [lon, setLon] = useState(''), [error, setError] = useState('')
  const history = useRef<FieldGeometry[]>([structuredClone(geometry)]), position = useRef(0), replay = useRef(false)
  const [, refresh] = useState(0)
  const polygons = geometry.kind === 'geojson' ? geometry.geojson.type === 'Polygon' ? [geometry.geojson.coordinates] : geometry.geojson.coordinates : null
  const safePart = polygons ? Math.min(part, Math.max(0, polygons.length - 1)) : 0
  const safeRing = polygons ? Math.min(ring, Math.max(0, (polygons[safePart]?.length || 1) - 1)) : 0
  const points = polygons ? (polygons[safePart]?.[safeRing] || []).slice(0,-1).map(([lon,lat]) => ({lat,lon})) : geometry.kind === 'polygon' ? geometry.points : []
  const selected = points[Math.min(vertex, Math.max(0, points.length - 1))]
  useEffect(() => { setLat(selected ? String(selected.lat) : ''); setLon(selected ? String(selected.lon) : '') }, [selected?.lat, selected?.lon, vertex, safePart, safeRing])
  useEffect(() => {
    if (externalHistory) return
    if (replay.current) { replay.current = false; return }
    if (JSON.stringify(history.current[position.current]) !== JSON.stringify(geometry)) {
      history.current = [...history.current.slice(0,position.current + 1), structuredClone(geometry)].slice(-50)
      position.current = history.current.length - 1; refresh(v => v + 1)
    }
  }, [geometry, externalHistory])
  const restore = (delta: number) => { position.current += delta; replay.current = true; onChange(structuredClone(history.current[position.current])); refresh(v => v + 1) }
  const apply = (action: 'replace' | 'add' | 'remove') => {
    try {
      const parsedLat = decimalCoordinate(lat)
      const parsedLon = decimalCoordinate(lon)
      const point = { lat: parsedLat ?? Number.NaN, lon: parsedLon ?? Number.NaN }
      if (action !== 'remove' && (parsedLat === null || parsedLon === null || !validFieldPoint(point))) {
        throw new Error('Enter valid decimal latitude (-90 to 90) and longitude (-180 to 180). Blank is not zero.')
      }
      const next = points.map(p => ({...p})), index = Math.min(vertex, Math.max(0, points.length - 1))
      if (action === 'remove') next.splice(index,1)
      else if (action === 'add' || !points.length) next.splice(points.length ? index + 1 : 0,0,point)
      else next[index] = point
      if (polygons && geometry.kind === 'geojson') {
        if (next.length < 3) throw new Error('A retained ring needs at least three vertices. Other parts and holes are preserved.')
        const edited = structuredClone(geometry.geojson)
        const target = edited.type === 'Polygon' ? [edited.coordinates] : edited.coordinates
        target[safePart][safeRing] = [...next,next[0]].map(p => [p.lon,p.lat])
        onChange(completeBoundaryGeometry(edited))
      } else onChange(next.length ? {kind:'polygon', points:next, acres:estimatePolygonAcres(next)} : {kind:'none'})
      setVertex(Math.max(0, Math.min(action === 'add' ? index + 1 : index, next.length - 1))); setError('')
    } catch(cause) { setError((cause as Error).message) }
  }
  return <details className="geometry-coordinate-editor"><summary>Edit coordinates with keyboard</summary>
    <p>Edits update the map boundary draft. {inWizard ? 'Review it, then continue.' : 'Review it, then save or cancel.'} Coordinates use WGS84 latitude and longitude.</p>
    {geometry.kind === 'point' ? <p role="status">Legacy point location ({geometry.point.lat.toFixed(5)}, {geometry.point.lon.toFixed(5)}). Add at least three boundary vertices below, or draw/import a boundary on the map.</p> : null}
    <div className="geometry-coordinate-controls">
      {polygons ? <><label>Polygon<select value={safePart} onChange={e => {setPart(Number(e.target.value));setRing(0);setVertex(0)}}>{polygons.map((_,i)=><option key={i} value={i}>Part {i+1}</option>)}</select></label><label>Ring<select value={safeRing} onChange={e=>{setRing(Number(e.target.value));setVertex(0)}}>{polygons[safePart]?.map((_,i)=><option key={i} value={i}>{i ? `Hole ${i}` : 'Outer boundary'}</option>)}</select></label></> : null}
      {points.length ? <label>Vertex<select value={Math.min(vertex,points.length-1)} onChange={e=>setVertex(Number(e.target.value))}>{points.map((_,i)=><option key={i} value={i}>Vertex {i+1}</option>)}</select></label> : null}
      <label>Draft latitude<input inputMode="decimal" value={lat} onChange={e=>setLat(e.target.value)} /></label><label>Draft longitude<input inputMode="decimal" value={lon} onChange={e=>setLon(e.target.value)} /></label>
      {points.length ? <button type="button" onClick={()=>apply('replace')}>Update vertex</button> : null}
      <button type="button" onClick={()=>apply('add')}>{points.length ? 'Add vertex after' : 'Add vertex'}</button>
      <button type="button" disabled={!points.length} onClick={()=>apply('remove')}>Remove vertex</button>
      {!externalHistory ? <><button type="button" disabled={position.current === 0} onClick={()=>restore(-1)}>Undo coordinate edit</button><button type="button" disabled={position.current >= history.current.length-1} onClick={()=>restore(1)}>Redo coordinate edit</button></> : null}
    </div>{error ? <p role="alert">{error}</p> : null}
  </details>
}
