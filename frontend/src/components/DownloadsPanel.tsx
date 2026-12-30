import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api/client'
import type { FileEntry } from '../api/types'
import { formatBytes } from '../lib/format'

const DESC: Record<string, string> = {
  'pointcloud.ply': 'PLY · binary, RGB + confidence · MeshLab / CloudCompare',
  'pointcloud.las': 'LAS 1.2 · UTM (EPSG from georef.json) · QGIS / CloudCompare',
  'mesh.obj': 'OBJ (+ MTL) · textured triangle mesh',
  'model.glb': 'glTF 2.0 binary · web / AR viewers',
  'mesh.ply': 'PLY mesh · per-vertex colour',
  'dsm.tif': 'GeoTIFF DSM · UTM, ~1 m cells',
  'color.tif': 'GeoTIFF orthomosaic · UTM',
  'trajectory.geojson': 'GeoJSON · camera track + inliers, WGS84',
  'georef.json': 'similarity transform · UTM EPSG · ENU origin',
  'meta.json': 'viewer metadata · ENU bbox, trajectory, origin',
}

const GROUPS: { title: string; match: (p: string) => boolean }[] = [
  { title: 'Point cloud', match: (p) => p === 'pointcloud.ply' || p.endsWith('.las') },
  {
    title: 'Mesh',
    match: (p) => p.endsWith('.obj') || p.endsWith('.glb') || p === 'mesh.ply',
  },
  { title: 'GIS', match: (p) => p.endsWith('.tif') || p.endsWith('.geojson') },
  { title: 'Metadata', match: (p) => p.endsWith('.json') },
]

const base = (p: string) => p.split('/').pop() ?? p

function group(files: FileEntry[]) {
  const buckets = GROUPS.map((g) => ({ title: g.title, files: [] as FileEntry[] }))
  const other: FileEntry[] = []
  for (const f of files) {
    const name = base(f.path)
    const gi = GROUPS.findIndex((g) => g.match(name))
    if (gi >= 0) buckets[gi].files.push(f)
    else other.push(f)
  }
  if (other.length) buckets.push({ title: 'Other', files: other })
  return buckets.filter((b) => b.files.length > 0)
}

function Row({ jobId, file }: { jobId: string; file: FileEntry }) {
  const name = base(file.path)
  return (
    <a
      href={api.fileUrl(jobId, file.path)}
      download
      className="flex items-baseline justify-between gap-3 border-b border-[#242424] py-1.5 hover:bg-[#1a1a1a]"
    >
      <span className="min-w-0">
        <span className="font-mono text-[12px] text-[#ededed] underline underline-offset-2">
          {name}
        </span>
        <span className="block truncate text-[11px] text-[#999999]">
          {DESC[name] ?? file.path}
        </span>
      </span>
      <span className="shrink-0 font-mono text-[12px] text-[#999999]">
        {formatBytes(file.bytes)}
      </span>
    </a>
  )
}

export function DownloadsPanel({ jobId }: { jobId: string }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ['files', jobId],
    queryFn: () => api.getFiles(jobId),
  })
  const [thumbOk, setThumbOk] = useState(true)

  if (isLoading) return <p className="text-[13px] text-[#999999]">loading file list...</p>
  if (error) {
    return (
      <p className="text-[13px] text-[#f87171]">
        file list unavailable: {(error as Error).message}
      </p>
    )
  }

  const buckets = group(data ?? [])

  return (
    <div className="space-y-4">
      {buckets.map((b) => (
        <div key={b.title}>
          <h3 className="mb-1 text-[13px] font-bold text-[#ededed]">
            {b.title}
          </h3>
          <div>
            {b.files.map((f) => (
              <Row key={f.path} jobId={jobId} file={f} />
            ))}
          </div>
        </div>
      ))}

      <div>
        <h3 className="mb-1 text-[13px] font-bold text-[#ededed]">
          Report
        </h3>
        <a
          href={api.reportUrl(jobId, 'summary.md')}
          target="_blank"
          rel="noreferrer"
          className="font-mono text-[12px] text-[#ededed] underline underline-offset-2"
        >
          report/summary.md
        </a>
      </div>

      {thumbOk && (
        <figure className="w-full max-w-[220px]">
          <img
            src={api.reportUrl(jobId, 'mesh_preview.png')}
            alt="mesh preview"
            onError={() => setThumbOk(false)}
            className="border border-[#333333]"
          />
          <figcaption className="mt-1 text-[11px] text-[#999999]">
            report/mesh_preview.png
          </figcaption>
        </figure>
      )}
    </div>
  )
}
