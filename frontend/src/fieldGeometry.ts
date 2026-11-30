export type MapMode = 'inspect' | 'point' | 'boundary' | 'edit'

export type FieldPoint = {
  lat: number
  lon: number
}

export type CompleteBoundary = { type: 'Polygon'; coordinates: number[][][] } | { type: 'MultiPolygon'; coordinates: number[][][][] }

export type FieldGeometry =
  | { kind: 'none' }
  | { kind: 'geojson'; geojson: CompleteBoundary; acres: number }
  | { kind: 'point'; point: FieldPoint }
  | { kind: 'polygon'; points: FieldPoint[]; acres: number }

export const validFieldPoint = (point: FieldPoint): boolean =>
  Number.isFinite(point.lat) && Number.isFinite(point.lon) &&
  point.lat >= -90 && point.lat <= 90 && point.lon >= -180 && point.lon <= 180

const WGS84_A = 6_378_137.0
const WGS84_F = 1 / 298.257223563
const WGS84_E2 = 2 * WGS84_F - WGS84_F * WGS84_F
const WGS84_E = Math.sqrt(WGS84_E2)
const ACRES_PER_M2 = 1 / 4046.8564224
const INV_SQRT3 = 1 / Math.sqrt(3)

const authalicFactor = (latRad: number): number => {
  const sinLat = Math.sin(latRad)
  const eSin = WGS84_E * sinLat
  return (1 - WGS84_E2) * (sinLat / (1 - eSin * eSin) - (1 / (2 * WGS84_E)) * Math.log((1 - eSin) / (1 + eSin)))
}

/** Ellipsoidal WGS84 polygon area in square metres (matches pyproj Geod WGS84). */
export const estimatePolygonAreaM2 = (points: FieldPoint[]): number => {
  if (points.length < 3 || points.some((point) => !validFieldPoint(point))) {
    return 0
  }
  const toRad = Math.PI / 180
  let total = 0
  for (let index = 0; index < points.length; index += 1) {
    const current = points[index]
    const next = points[(index + 1) % points.length]
    const dLon = (next.lon - current.lon) * toRad
    if (dLon === 0) continue
    const lat1 = current.lat * toRad
    const lat2 = next.lat * toRad
    const mid = 0.5 * (lat1 + lat2)
    const half = 0.5 * (lat2 - lat1) * INV_SQRT3
    total += dLon * 0.5 * (authalicFactor(mid - half) + authalicFactor(mid + half))
  }
  return Math.abs(total) * (WGS84_A * WGS84_A) * 0.5
}

export const estimatePolygonAcres = (points: FieldPoint[]): number =>
  estimatePolygonAreaM2(points) * ACRES_PER_M2

export const geometryAreaM2 = (geometry: FieldGeometry): number | null => {
  if (geometry.kind === 'polygon') {
    const m2 = estimatePolygonAreaM2(geometry.points)
    return m2 > 0 ? m2 : null
  }
  if (geometry.kind === 'geojson') {
    const acres = estimateCompleteBoundaryAcres(geometry.geojson)
    return acres > 0 ? acres * 4046.8564224 : null
  }
  return null
}

const orientation = (a: FieldPoint, b: FieldPoint, c: FieldPoint): number =>
  (b.lon - a.lon) * (c.lat - a.lat) - (b.lat - a.lat) * (c.lon - a.lon)

const pointOnSegment = (a: FieldPoint, b: FieldPoint, point: FieldPoint): boolean => {
  const epsilon = 1e-12
  return (
    Math.abs(orientation(a, b, point)) <= epsilon &&
    point.lon >= Math.min(a.lon, b.lon) - epsilon &&
    point.lon <= Math.max(a.lon, b.lon) + epsilon &&
    point.lat >= Math.min(a.lat, b.lat) - epsilon &&
    point.lat <= Math.max(a.lat, b.lat) + epsilon
  )
}

const segmentsIntersect = (a: FieldPoint, b: FieldPoint, c: FieldPoint, d: FieldPoint): boolean => {
  const epsilon = 1e-12
  const abC = orientation(a, b, c)
  const abD = orientation(a, b, d)
  const cdA = orientation(c, d, a)
  const cdB = orientation(c, d, b)
  if (
    ((abC > epsilon && abD < -epsilon) || (abC < -epsilon && abD > epsilon)) &&
    ((cdA > epsilon && cdB < -epsilon) || (cdA < -epsilon && cdB > epsilon))
  ) {
    return true
  }
  return (
    pointOnSegment(a, b, c) ||
    pointOnSegment(a, b, d) ||
    pointOnSegment(c, d, a) ||
    pointOnSegment(c, d, b)
  )
}

export const polygonSelfIntersects = (points: FieldPoint[]): boolean => {
  if (points.length < 4) {
    return false
  }
  const segmentCount = points.length
  for (let left = 0; left < segmentCount; left += 1) {
    const leftNext = (left + 1) % segmentCount
    for (let right = left + 1; right < segmentCount; right += 1) {
      const rightNext = (right + 1) % segmentCount
      if (leftNext === right || rightNext === left) {
        continue
      }
      if (segmentsIntersect(points[left], points[leftNext], points[right], points[rightNext])) {
        return true
      }
    }
  }
  return false
}

export const fieldGeometryIssue = (geometry: FieldGeometry): string | null => {
  if (geometry.kind === 'none') {
    return 'Draw or import a field boundary first.'
  }
  if (geometry.kind === 'geojson') return completeBoundaryIssue(geometry.geojson)
  if (geometry.kind === 'point') {
    return validFieldPoint(geometry.point) ? null : 'Field point coordinates are invalid.'
  }
  if (geometry.points.some((point) => !validFieldPoint(point))) {
    return 'Boundary coordinates are invalid.'
  }
  if (geometry.points.length < 3) {
    return 'Add at least three boundary vertices.'
  }
  if (polygonSelfIntersects(geometry.points)) {
    return 'Boundary edges cross. Edit the vertices before intersecting or saving.'
  }
  if (!Number.isFinite(geometry.acres) || geometry.acres <= 0 || estimatePolygonAcres(geometry.points) <= 0) {
    return 'Boundary vertices must enclose an area.'
  }
  return null
}

export const isUsableFieldGeometry = (geometry: FieldGeometry): boolean => fieldGeometryIssue(geometry) === null

/** Preserve complete imported boundaries. Server validation owns topology/CRS. */
export function completeBoundaryIssue(value: CompleteBoundary): string | null {
  const polygons = value.type === 'Polygon' ? [value.coordinates] : value.coordinates
  if (!Array.isArray(polygons) || !polygons.length) return 'Boundary polygons are missing.'
  let vertices = 0
  let totalAcres = 0
  for (const polygon of polygons) {
    if (!Array.isArray(polygon) || !polygon.length) return 'Boundary rings are missing.'
    let polygonAcres = 0
    for (let ringIndex = 0; ringIndex < polygon.length; ringIndex += 1) {
      const ring = polygon[ringIndex]
      if (!Array.isArray(ring) || ring.length < 4) return 'Each boundary ring needs at least four closed positions.'
      for (const point of ring) {
        if (!Array.isArray(point) || point.length !== 2 || !validFieldPoint({ lon: point[0], lat: point[1] })) return 'Boundary coordinates are invalid.'
        if (++vertices > 10000) return 'Boundary exceeds the 10,000-position limit.'
      }
      if (ring[0][0] !== ring[ring.length - 1][0] || ring[0][1] !== ring[ring.length - 1][1]) return 'Boundary rings must be closed.'
      const openPoints = ring.slice(0, -1).map(([lon, lat]) => ({ lat, lon }))
      if (polygonSelfIntersects(openPoints)) return 'Boundary edges cross. Edit the vertices before intersecting or saving.'
      const ringAcres = estimatePolygonAcres(openPoints)
      if (ringIndex === 0 && ringAcres <= 0) return 'Boundary vertices must enclose an area.'
      polygonAcres += (ringIndex === 0 ? 1 : -1) * ringAcres
    }
    if (polygonAcres <= 0) return 'Boundary vertices must enclose an area.'
    totalAcres += polygonAcres
  }
  if (!Number.isFinite(totalAcres) || totalAcres <= 0) return 'Boundary vertices must enclose an area.'
  return null
}

export function completeBoundaryGeometry(value: CompleteBoundary): FieldGeometry {
  const issue = completeBoundaryIssue(value)
  if (issue) throw new Error(issue)
  const polygons = value.type === 'Polygon' ? [value.coordinates] : value.coordinates
  const acres = polygons.reduce((total, polygon) => total + polygon.reduce((area, ring, index) =>
    area + (index === 0 ? 1 : -1) * estimatePolygonAcres(ring.slice(0, -1).map(([lon, lat]) => ({ lon, lat }))), 0), 0)
  return { kind: 'geojson', geojson: structuredClone(value), acres }
}

export function fieldGeometryGeoJson(geometry: FieldGeometry): { type: string; coordinates: unknown } | null {
  if (geometry.kind === 'none') return null
  if (geometry.kind === 'geojson') return geometry.geojson
  if (geometry.kind === 'point') return { type: 'Point', coordinates: [geometry.point.lon, geometry.point.lat] }
  const ring = geometry.points.map(({ lon, lat }) => [lon, lat])
  if (ring.length && (ring[0][0] !== ring[ring.length - 1][0] || ring[0][1] !== ring[ring.length - 1][1])) ring.push(ring[0])
  return { type: 'Polygon', coordinates: [ring] }
}

export function boundaryPoints(geometry: FieldGeometry): FieldPoint[] {
  if (geometry.kind === 'polygon') return geometry.points
  if (geometry.kind !== 'geojson') return []
  const polygons = geometry.geojson.type === 'Polygon' ? [geometry.geojson.coordinates] : geometry.geojson.coordinates
  return polygons.flatMap(polygon => polygon.flatMap(ring => ring.map(([lon, lat]) => ({ lon, lat }))))
}

export type EditableRing = {
  partIndex: number
  ringIndex: number
  isHole: boolean
  points: FieldPoint[]
}

export function editableBoundaryRings(geometry: FieldGeometry): EditableRing[] {
  if (geometry.kind === 'polygon') {
    return [{ partIndex: 0, ringIndex: 0, isHole: false, points: geometry.points }]
  }
  if (geometry.kind !== 'geojson') return []
  const polygons = geometry.geojson.type === 'Polygon' ? [geometry.geojson.coordinates] : geometry.geojson.coordinates
  const rings: EditableRing[] = []
  polygons.forEach((polygon, partIndex) => {
    polygon.forEach((ring, ringIndex) => {
      const open = ring.length > 1 && ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]
        ? ring.slice(0, -1)
        : ring
      rings.push({
        partIndex,
        ringIndex,
        isHole: ringIndex > 0,
        points: open.map(([lon, lat]) => ({ lat, lon })),
      })
    })
  })
  return rings
}

export function estimateCompleteBoundaryAcres(value: CompleteBoundary): number {
  const polygons = value.type === 'Polygon' ? [value.coordinates] : value.coordinates
  return Math.max(
    0,
    polygons.reduce((total, polygon) => total + polygon.reduce((area, ring, index) =>
      area + (index === 0 ? 1 : -1) * estimatePolygonAcres(ring.slice(0, -1).map(([lon, lat]) => ({ lon, lat }))), 0), 0),
  )
}

export function updateBoundaryRing(
  geometry: FieldGeometry,
  partIndex: number,
  ringIndex: number,
  nextPoints: FieldPoint[],
): FieldGeometry {
  if (geometry.kind === 'polygon') {
    return { kind: 'polygon', points: nextPoints, acres: estimatePolygonAcres(nextPoints) }
  }
  if (geometry.kind !== 'geojson' || nextPoints.length < 3) return geometry
  const edited = structuredClone(geometry.geojson)
  const polygons = edited.type === 'Polygon' ? [edited.coordinates] : edited.coordinates
  if (!polygons[partIndex]?.[ringIndex]) return geometry
  polygons[partIndex][ringIndex] = [...nextPoints, nextPoints[0]].map(point => [point.lon, point.lat])
  return { kind: 'geojson', geojson: edited, acres: estimateCompleteBoundaryAcres(edited) }
}

export function isSinglePolygonGeometry(geometry: FieldGeometry): boolean {
  return geometry.kind === 'polygon' || (geometry.kind === 'geojson' && geometry.geojson.type === 'Polygon')
}

export function isBoundaryGeometry(
  geometry: FieldGeometry,
): geometry is Extract<FieldGeometry, { kind: 'polygon' | 'geojson' }> {
  return geometry.kind === 'polygon' || geometry.kind === 'geojson'
}

export function hasEditableBoundary(
  geometry: FieldGeometry,
): geometry is Extract<FieldGeometry, { kind: 'polygon' | 'geojson' }> {
  return geometry.kind === 'geojson' || (geometry.kind === 'polygon' && geometry.points.length >= 3)
}

export function fieldBoundaryIssue(geometry: FieldGeometry): string | null {
  if (geometry.kind === 'point') {
    return 'Fields require a polygon boundary. Draw or import a boundary to replace this legacy point.'
  }
  return fieldGeometryIssue(geometry)
}

export function sameFieldGeometry(left: FieldGeometry, right: FieldGeometry): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}

export type GeometryHistory = {
  entries: FieldGeometry[]
  index: number
}

const MAX_GEOMETRY_HISTORY = 50

export function createGeometryHistory(initial: FieldGeometry): GeometryHistory {
  return { entries: [structuredClone(initial)], index: 0 }
}

export function currentGeometryHistory(history: GeometryHistory): FieldGeometry {
  return history.entries[history.index] ?? { kind: 'none' }
}

export function pushGeometryHistory(history: GeometryHistory, next: FieldGeometry): GeometryHistory {
  const current = history.entries[history.index]
  if (current && sameFieldGeometry(current, next)) return history
  const entries = [...history.entries.slice(0, history.index + 1), structuredClone(next)].slice(-MAX_GEOMETRY_HISTORY)
  return { entries, index: entries.length - 1 }
}

export function undoGeometryHistory(history: GeometryHistory): GeometryHistory {
  if (history.index <= 0) return history
  return { ...history, index: history.index - 1 }
}

export function redoGeometryHistory(history: GeometryHistory): GeometryHistory {
  if (history.index >= history.entries.length - 1) return history
  return { ...history, index: history.index + 1 }
}
