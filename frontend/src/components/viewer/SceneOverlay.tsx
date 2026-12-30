import { formatInt } from '../../lib/format'
import type { SceneInfo } from './SceneCanvas'

interface Props {
  points: number
  triangles: number
  info: SceneInfo | null
  loading: boolean
  error: string | null
  unitsLabel: string
}

function niceLength(raw: number): number {
  const p = 10 ** Math.floor(Math.log10(raw))
  const n = raw / p
  const m = n < 1.5 ? 1 : n < 3.5 ? 2 : n < 7.5 ? 5 : 10
  return m * p
}

export function SceneOverlay({
  points,
  triangles,
  info,
  loading,
  error,
  unitsLabel,
}: Props) {
  let barPx = 0
  let barLabel = '—'
  if (info && info.mppx > 0 && Number.isFinite(info.mppx)) {
    const len = niceLength(info.mppx * 90)
    // km rollup only makes sense for real metres, not relative/unscaled units.
    barLabel =
      unitsLabel === 'm' && len >= 1000 ? `${len / 1000} km` : `${len} ${unitsLabel}`
    barPx = Math.min(240, len / info.mppx)
  }

  return (
    <div className="pointer-events-none absolute inset-0 select-none">
      <div className="absolute left-2 top-2 bg-[#121212]/80 px-2 py-0.5 font-mono text-[11px] text-[#cccccc]">
        {formatInt(points)} pts · {formatInt(triangles)} tris
      </div>

      <div className="absolute right-2 top-2 flex flex-col items-center bg-[#121212]/80 px-2 py-1">
        <svg
          width="20"
          height="20"
          viewBox="0 0 24 24"
          style={{ transform: `rotate(${info?.northRad ?? 0}rad)` }}
        >
          <path d="M12 2 L16 20 L12 15 L8 20 Z" fill="#ededed" />
        </svg>
        <span className="font-mono text-[10px] text-[#cccccc]">N</span>
      </div>

      <div className="absolute bottom-2 left-2 flex flex-col gap-0.5">
        <div
          className="h-1 border-x border-b border-[#d4d4d4] bg-[#d4d4d4]/20"
          style={{ width: `${barPx}px` }}
        />
        <span className="font-mono text-[10px] text-[#cccccc]">{barLabel}</span>
      </div>

      {(loading || error) && (
        <div className="absolute inset-0 flex items-center justify-center">
          <div
            className={`border px-3 py-2 text-[13px] ${
              error
                ? 'border-[#f87171] bg-[#181818] text-[#f87171]'
                : 'border-[#444444] bg-[#181818] text-[#ededed]'
            }`}
          >
            {error ? `viewer error: ${error}` : 'loading 3D model...'}
          </div>
        </div>
      )}
    </div>
  )
}
