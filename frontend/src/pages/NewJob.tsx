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
