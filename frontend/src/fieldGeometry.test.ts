import { describe, expect, it } from 'vitest'

import {
  editableBoundaryRings,
  estimatePolygonAcres,
  fieldGeometryIssue,
  isSinglePolygonGeometry,
  polygonSelfIntersects,
  sameFieldGeometry,
  updateBoundaryRing,
  type FieldGeometry,
} from './fieldGeometry'

describe('field geometry validity', () => {
  const rectangle = [
    { lat: 49.862, lon: -99.965 },
    { lat: 49.862, lon: -99.935 },
    { lat: 49.878, lon: -99.935 },
    { lat: 49.878, lon: -99.965 },
  ]

  it('accepts a simple field polygon', () => {
    expect(polygonSelfIntersects(rectangle)).toBe(false)
    expect(fieldGeometryIssue({ kind: 'polygon', points: rectangle, acres: estimatePolygonAcres(rectangle) })).toBeNull()
  })

  it('rejects a self-crossing field polygon', () => {
    const bowTie = [rectangle[0], rectangle[2], rectangle[1], rectangle[3]]
    expect(polygonSelfIntersects(bowTie)).toBe(true)
    expect(fieldGeometryIssue({ kind: 'polygon', points: bowTie, acres: estimatePolygonAcres(bowTie) })).toMatch(/edges cross/i)
  })

  it('keeps incomplete drafts out of intersect and save workflows', () => {
    expect(fieldGeometryIssue({ kind: 'polygon', points: rectangle.slice(0, 2), acres: 0 })).toMatch(/at least three/i)
  })

  it('keeps a location marker distinct from a boundary and rejects invalid coordinates', () => {
    expect(fieldGeometryIssue({ kind: 'point', point: rectangle[0] })).toBeNull()
    expect(fieldGeometryIssue({ kind: 'point', point: { lat: 91, lon: -99 } })).toMatch(/coordinates are invalid/i)
    const invalid = [{ lat: Number.NaN, lon: -99.965 }, ...rectangle.slice(1)]
    expect(estimatePolygonAcres(invalid)).toBe(0)
    expect(fieldGeometryIssue({ kind: 'polygon', points: invalid, acres: Number.NaN })).toMatch(/coordinates are invalid/i)
  })

  it('extracts and updates polygon and geojson rings while preserving holes and parts', () => {
    const outer = [[-113.6, 53.3], [-113.5, 53.3], [-113.5, 53.4], [-113.6, 53.3]]
    const hole = [[-113.58, 53.32], [-113.56, 53.32], [-113.56, 53.34], [-113.58, 53.32]]
    const geojson: FieldGeometry = {
      kind: 'geojson',
      geojson: { type: 'Polygon', coordinates: [outer, hole] },
      acres: 100,
    }
    expect(isSinglePolygonGeometry(geojson)).toBe(true)
    const rings = editableBoundaryRings(geojson)
    expect(rings).toHaveLength(2)
    expect(rings[0].isHole).toBe(false)
    expect(rings[1].isHole).toBe(true)
    const updated = updateBoundaryRing(geojson, 0, 1, [
      { lat: 53.321, lon: -113.58 },
      { lat: 53.32, lon: -113.56 },
      { lat: 53.34, lon: -113.56 },
    ])
    expect(sameFieldGeometry(geojson, updated)).toBe(false)
    expect(updated.kind === 'geojson' && updated.geojson.coordinates[0]).toEqual(outer)
    expect(updated.kind === 'geojson' && updated.geojson.coordinates[1][0]).toEqual([-113.58, 53.321])
    const bowTieGeoJson: FieldGeometry = {
      kind: 'geojson',
      geojson: {
        type: 'Polygon',
        coordinates: [[[-113.6, 53.3], [-113.5, 53.4], [-113.5, 53.3], [-113.6, 53.4], [-113.6, 53.3]]],
      },
      acres: 1,
    }
    expect(fieldGeometryIssue(bowTieGeoJson)).toMatch(/edges cross/i)
  })
})
