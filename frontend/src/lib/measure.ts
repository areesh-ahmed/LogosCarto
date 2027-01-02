import type { ViewerMeta } from '../api/types'
import type { ScaleInfo } from './scale'

export type Vec3 = { x: number; y: number; z: number }
export type MeasureTool = 'distance' | 'area' | 'height' | 'inspect'

export interface Measurement {
  id: string
  tool: MeasureTool
  points: Vec3[]
  label: string // one-line summary for the sidebar
  detail: [string, string][] // label / formatted value, for copy-to-clipboard
}

export const TOOL_HINT: Record<MeasureTool, string> = {
  distance: 'click 2 points — 3D, horizontal and ΔZ',
  area: 'click vertices, then Enter or double-click to close',
  height: 'click 2 points — vertical difference',
  inspect: 'click a point — local X/Y/Z (+ lat/lon/alt if georeferenced)',
}

export const TOOL_POINTS: Record<MeasureTool, number> = {
  distance: 2,
  height: 2,
  inspect: 1,
  area: 0, // variable, closed explicitly
}

const R_EARTH = 6378137

const d3 = (a: Vec3, b: Vec3) =>
  Math.hypot(b.x - a.x, b.y - a.y, b.z - a.z)
const dXY = (a: Vec3, b: Vec3) => Math.hypot(b.x - a.x, b.y - a.y)

function polygonAreaXY(pts: Vec3[]): number {
  let s = 0
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i]
    const b = pts[(i + 1) % pts.length]
    s += a.x * b.y - b.x * a.y
  }
  return Math.abs(s) / 2
}

function perimeterXY(pts: Vec3[]): number {
  let s = 0
  for (let i = 0; i < pts.length; i++) s += dXY(pts[i], pts[(i + 1) % pts.length])
  return s
}

function segmentsIntersectXY(a: Vec3, b: Vec3, c: Vec3, d: Vec3): boolean {
  const cross = (o: Vec3, p: Vec3, q: Vec3) =>
    (p.x - o.x) * (q.y - o.y) - (p.y - o.y) * (q.x - o.x)
  const d1 = cross(a, b, c)
  const d2 = cross(a, b, d)
  const d3 = cross(c, d, a)
  const d4 = cross(c, d, b)
  return d1 * d2 < 0 && d3 * d4 < 0
}

function hasSelfIntersectionXY(pts: Vec3[]): boolean {
  const n = pts.length
  if (n < 4) return false
  for (let i = 0; i < n; i++) {
    const a = pts[i]
    const b = pts[(i + 1) % n]
    for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue
      if (segmentsIntersectXY(a, b, pts[j], pts[(j + 1) % n])) return true
    }
  }
  return false
}

export function enuToGeodetic(
  p: Vec3,
  origin: ViewerMeta['origin'],
): { lat: number; lon: number; alt: number } {
  if (!origin) return { lat: 0, lon: 0, alt: 0 }
  const lat = origin.lat + (p.y / R_EARTH) * (180 / Math.PI)
  const lon =
    origin.lon +
    (p.x / (R_EARTH * Math.cos((origin.lat * Math.PI) / 180))) * (180 / Math.PI)
  return { lat, lon, alt: origin.alt + p.z }
}

/** The four bbox_enu XY corners as [lat, lon] (same tangent approx as Inspect). */
export function bboxFootprintLatLng(meta: ViewerMeta): [number, number][] {
  if (!meta.origin) return []
  const { min, max } = meta.bbox_enu
  const z = (min[2] + max[2]) / 2
  const corners: Vec3[] = [
    { x: min[0], y: min[1], z },
    { x: max[0], y: min[1], z },
    { x: max[0], y: max[1], z },
    { x: min[0], y: max[1], z },
  ]
  return corners.map((c) => {
    const g = enuToGeodetic(c, meta.origin)
    return [g.lat, g.lon]
  })
}

export function buildMeasurement(
  tool: MeasureTool,
  points: Vec3[],
  meta: ViewerMeta,
  scale: ScaleInfo,
): Measurement {
  const u = scale.unitsLabel
  const val = (v: number) => `${v.toFixed(3)} ${u}`
  const id = `${tool}-${Date.now().toString(36)}-${Math.floor(Math.random() * 1e4)}`
  let label = ''
  let detail: [string, string][] = []

  if (tool === 'distance') {
    const [a, b] = points
    const total = d3(a, b)
    detail = [
      ['3D distance', val(total)],
      ['Horizontal', val(dXY(a, b))],
      ['ΔZ', val(b.z - a.z)],
    ]
    label = `Distance ${total.toFixed(2)} ${u}`
  } else if (tool === 'height') {
    const [a, b] = points
    const dz = Math.abs(b.z - a.z)
    detail = [
      ['Height difference', val(dz)],
      ['Z (a)', val(a.z)],
      ['Z (b)', val(b.z)],
    ]
    label = `Height ${dz.toFixed(2)} ${u}`
  } else if (tool === 'area') {
    const area = polygonAreaXY(points)
    detail = [
      ['Area (2D planar XY)', `${area.toFixed(2)} ${u}²`],
      ['Perimeter', val(perimeterXY(points))],
      ['Vertices', String(points.length)],
    ]
    if (hasSelfIntersectionXY(points)) {
      detail.push(['Warning', 'polygon edges self-intersect; area may be inaccurate'])
    }
    label = `Area ${area.toFixed(1)} ${u}² (2D)`
  } else {
    const p = points[0]
    detail = [['E / N / U', `${p.x.toFixed(2)}, ${p.y.toFixed(2)}, ${p.z.toFixed(2)} ${u}`]]
    if (scale.georeferenced) {
      const g = enuToGeodetic(p, meta.origin)
      detail.push(
        ['Latitude', g.lat.toFixed(7)],
        ['Longitude', g.lon.toFixed(7)],
        ['Altitude', `${g.alt.toFixed(2)} m (${meta.height_ref})`],
      )
    }
    label = `Point ${p.x.toFixed(1)}, ${p.y.toFixed(1)}, ${p.z.toFixed(1)}`
  }

  return { id, tool, points, label, detail }
}

export function centroidXY(pts: Vec3[]): Vec3 {
  const c = pts.reduce(
    (acc, p) => ({ x: acc.x + p.x, y: acc.y + p.y, z: acc.z + p.z }),
    { x: 0, y: 0, z: 0 },
  )
  const n = pts.length || 1
  return { x: c.x / n, y: c.y / n, z: c.z / n }
}

export function midpoint(a: Vec3, b: Vec3): Vec3 {
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, z: (a.z + b.z) / 2 }
}
