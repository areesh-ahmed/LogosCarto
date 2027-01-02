import { useQuery } from '@tanstack/react-query'
import type { FormEvent } from 'react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import type { Preset, ReconstructionEngine } from '../api/types'
import { FileDrop } from '../components/FileDrop'
import { ProgressBar } from '../components/ProgressBar'
import { SegmentedControl } from '../components/SegmentedControl'
import { Toggle } from '../components/Toggle'

const MB = 1024 ** 2
const DEFAULT_MAX_UPLOAD_MB = 2048

const PRESETS: { value: Preset; label: string; hint: string }[] = [
  { value: 'fast', label: 'fast', hint: 'preview, ~minutes, 150 keyframes' },
  { value: 'balanced', label: 'balanced', hint: 'default, 300 keyframes' },
  { value: 'accurate', label: 'accurate', hint: 'slow, max detail, 600 keyframes' },
]

const ENGINES: { value: ReconstructionEngine; label: string; hint: string }[] = [
  { value: 'logoscarto', label: 'LogosCarto', hint: 'Default: fast internal pipeline (pycolmap + MVS + Poisson)' },
  { value: 'odm', label: 'OpenDroneMap', hint: 'External OpenDroneMap Docker reconstruction engine' },
]

const ODM_QUALITIES = ['', 'lowest', 'low', 'medium', 'high', 'ultra'] as const

export function NewJob() {
  const navigate = useNavigate()
  const { data: health } = useQuery({
    queryKey: ['health'],
    queryFn: () => api.getHealth(),
    staleTime: 30_000,
  })
  const maxUploadBytes = (health?.max_upload_mb ?? DEFAULT_MAX_UPLOAD_MB) * MB

  const [video, setVideo] = useState<File | null>(null)
  const [videoErr, setVideoErr] = useState<string>()
  const [telemetry, setTelemetry] = useState<File | null>(null)
  const [telErr, setTelErr] = useState<string>()
  const [preset, setPreset] = useState<Preset>('balanced')
  const [engine, setEngine] = useState<ReconstructionEngine>('logoscarto')
  const [maskDynamic, setMaskDynamic] = useState(false)
  const [offset, setOffset] = useState('0')
  const [altitude, setAltitude] = useState('')
  const [hfov, setHfov] = useState('')
  const [odmFeatureQuality, setOdmFeatureQuality] = useState('')
  const [odmPcQuality, setOdmPcQuality] = useState('')
  const [odmMeshSize, setOdmMeshSize] = useState('')
  const [odmOctreeDepth, setOdmOctreeDepth] = useState('')

  const [submitting, setSubmitting] = useState(false)
  const [uploadFrac, setUploadFrac] = useState(0)
  const [submitErr, setSubmitErr] = useState<string>()

  async function submit(e: FormEvent) {
    e.preventDefault()
    setSubmitErr(undefined)
    if (!video) {
      setSubmitErr('a video file is required')
      return
    }
    if (videoErr || telErr) return

    setSubmitting(true)
    setUploadFrac(0)
    try {
      const { job_id } = await api.createJob(
        {
          video,
          telemetry: telemetry ?? undefined,
          preset,
          engine,
          mask_dynamic: maskDynamic,
          telemetry_offset_s: Number(offset) || 0,
          assumed_altitude_m: altitude.trim() ? Number(altitude) : undefined,
          hfov_deg: hfov.trim() ? Number(hfov) : undefined,
          odm:
            engine === 'odm'
              ? {
                  feature_quality: odmFeatureQuality || undefined,
                  pc_quality: odmPcQuality || undefined,
                  mesh_size: odmMeshSize.trim() ? Number(odmMeshSize) : undefined,
                  mesh_octree_depth: odmOctreeDepth.trim() ? Number(odmOctreeDepth) : undefined,
                }
              : undefined,
        },
        setUploadFrac,
      )
      navigate(`/jobs/${job_id}`)
    } catch (err) {
      setSubmitErr((err as Error).message || 'submit failed')
      setSubmitting(false)
    }
  }

  return (
    <form onSubmit={submit} className="space-y-5">
      <h1 className="text-[22px] font-bold tracking-tight text-[#ededed]">New job</h1>

      <FileDrop
        label="Drone video"
        accept={['.mp4', '.mov', '.mkv', '.avi']}
        maxBytes={maxUploadBytes}
        file={video}
        error={videoErr}
        onFile={(f, err) => {
          setVideo(f)
          setVideoErr(err)
        }}
      />

      <FileDrop
        label="Telemetry"
        optional
        accept={['.srt', '.csv']}
        maxBytes={Math.min(64 * MB, maxUploadBytes)}
        file={telemetry}
        error={telErr}
        onFile={(f, err) => {
          setTelemetry(f)
          setTelErr(err)
        }}
      />

      <SegmentedControl
        label="Reconstruction engine"
        options={ENGINES}
        value={engine}
        onChange={setEngine}
      />

      <SegmentedControl
        label="Preset"
        options={PRESETS}
        value={preset}
        onChange={setPreset}
      />

      <Toggle
        sectionLabel="Dynamic objects"
        label="Mask dynamic objects"
        hint="YOLO segmentation removes people / vehicles before SfM"
        checked={maskDynamic}
        onChange={setMaskDynamic}
      />

      <div>
        <label className="block">
          <span className="mb-1.5 block text-[14px] font-bold text-[#ededed]">
            Telemetry offset (s)
          </span>
          <input
            type="number"
            step="0.1"
            value={offset}
            onChange={(e) => setOffset(e.target.value)}
            className="w-36"
          />
        </label>
      </div>

      <div>
        <label className="block">
          <span className="mb-1.5 block text-[14px] font-bold text-[#ededed]">
            Approx. flight altitude (m)
          </span>
          <input
            type="number"
            step="1"
            min="0"
            value={altitude}
            onChange={(e) => setAltitude(e.target.value)}
            className="w-36"
          />
        </label>
        <p className="mt-1 text-[12px] text-[#999999]">
          used only when no telemetry is uploaded
        </p>
      </div>

      <details className="border-t border-[#333333] pt-3">
        <summary className="cursor-pointer text-[13px] font-bold text-[#ededed]">
          Advanced options
        </summary>
        <div className="mt-3 space-y-4">
          <div>
            <label className="block">
              <span className="mb-1.5 block text-[13px] font-bold text-[#ededed]">
                Horizontal FOV (deg)
              </span>
              <input
                type="number"
                step="0.5"
                min="1"
                max="179"
                value={hfov}
                onChange={(e) => setHfov(e.target.value)}
                className="w-36"
              />
            </label>
            <p className="mt-1 text-[12px] text-[#999999]">
              optional camera focal prior for SfM
            </p>
          </div>

          {engine === 'odm' && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <label className="block">
                <span className="mb-1.5 block text-[13px] font-bold text-[#ededed]">
                  ODM feature quality
                </span>
                <select
                  value={odmFeatureQuality}
                  onChange={(e) => setOdmFeatureQuality(e.target.value)}
                  className="w-36"
                >
                  {ODM_QUALITIES.map((q) => (
                    <option key={q || 'preset'} value={q}>
                      {q || '(preset default)'}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block">
                <span className="mb-1.5 block text-[13px] font-bold text-[#ededed]">
                  ODM point cloud quality
                </span>
                <select
                  value={odmPcQuality}
                  onChange={(e) => setOdmPcQuality(e.target.value)}
                  className="w-36"
                >
                  {ODM_QUALITIES.map((q) => (
                    <option key={q || 'preset'} value={q}>
                      {q || '(preset default)'}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block">
                <span className="mb-1.5 block text-[13px] font-bold text-[#ededed]">
                  ODM mesh size
                </span>
                <input
                  type="number"
                  min="1"
                  step="10000"
                  value={odmMeshSize}
                  onChange={(e) => setOdmMeshSize(e.target.value)}
                  className="w-36"
                />
              </label>

              <label className="block">
                <span className="mb-1.5 block text-[13px] font-bold text-[#ededed]">
                  ODM octree depth (1–14)
                </span>
                <input
                  type="number"
                  min="1"
                  max="14"
                  step="1"
                  value={odmOctreeDepth}
                  onChange={(e) => setOdmOctreeDepth(e.target.value)}
                  className="w-36"
                />
              </label>
            </div>
          )}
        </div>
      </details>

      {submitting && (
        <div className="space-y-1">
          <ProgressBar value={uploadFrac} className="max-w-xs" />
          <p className="font-mono text-[12px] text-[#999999]">
            uploading... {Math.round(uploadFrac * 100)}%
          </p>
        </div>
      )}

      {submitErr && <p className="text-[13px] text-[#f87171]">{submitErr}</p>}

      <div className="pt-1">
        <button type="submit" disabled={submitting} className="lc-btn">
          {submitting ? 'Submitting...' : 'Start job'}
        </button>
      </div>
    </form>
  )
}
