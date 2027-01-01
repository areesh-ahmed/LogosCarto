import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, ApiError } from '../api/client'
import { LogPanel } from '../components/LogPanel'
import { Panel } from '../components/Panel'
import { ProgressBar } from '../components/ProgressBar'
import { ResultsTabs } from '../components/ResultsTabs'
import { StateBadge } from '../components/StateBadge'
import { Stepper } from '../components/Stepper'
import { elapsedSeconds, formatSeconds } from '../lib/format'
import { scaleInfoFor } from '../lib/scale'

export function JobDetail() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const logRef = useRef<HTMLDivElement>(null)
  const qc = useQueryClient()

  const { data: job, error, isLoading } = useQuery({
    queryKey: ['job', id],
    queryFn: () => api.getJob(id as string),
    enabled: !!id,
    refetchInterval: (q) => {
      const st = q.state.data?.state
      return st === 'queued' || st === 'running' ? 1500 : false
    },
  })

  const cancelMut = useMutation({
    mutationFn: () => api.cancelJob(id as string),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['job', id] })
      void qc.invalidateQueries({ queryKey: ['jobs'] })
    },
  })

  const deleteMut = useMutation({
    mutationFn: () => api.deleteJob(id as string),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['jobs'] })
      navigate('/')
    },
  })

  if (isLoading) return <p className="text-[13px] text-[#999999]">loading...</p>
  if (error) {
    const notFound = error instanceof ApiError && error.status === 404
    return (
      <div className="space-y-2">
        <p className="text-[13px] text-[#f87171]">
          {notFound ? `No job "${id}".` : (error as Error).message}
        </p>
        <Link to="/" className="text-[13px] text-[#ededed] underline underline-offset-2">
          ← all jobs
        </Link>
      </div>
    )
  }
  if (!job) return null

  const active = job.state === 'queued' || job.state === 'running'
  const total = active
    ? elapsedSeconds(job.created_at)
    : elapsedSeconds(job.created_at, job.updated_at)
  const scale = scaleInfoFor(job)
  const hasScaleStage =
    job.metrics?.stages?.georef !== undefined ||
    job.metrics?.stages?.normalize !== undefined
  const unscaled = hasScaleStage && !scale.georeferenced

  return (
    <div className="space-y-5">
      <div>
        <Link to="/" className="text-[12px] text-[#999999] underline underline-offset-2 hover:text-[#ededed]">
          ← all jobs
        </Link>
        <div className="mt-2 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-2">
          <h1 className="font-mono text-[20px] font-bold text-[#ededed]">{job.job_id}</h1>
          {active ? (
            <button
              type="button"
              disabled={cancelMut.isPending}
              onClick={() => {
                if (window.confirm('Cancel this job? Any completed stages are kept.')) {
                  cancelMut.mutate()
                }
              }}
              className="lc-btn"
            >
              {cancelMut.isPending ? 'Cancelling...' : 'Cancel'}
            </button>
          ) : (
            <button
              type="button"
              disabled={deleteMut.isPending}
              onClick={() => {
                if (window.confirm('Delete this job and all of its files?')) {
                  deleteMut.mutate()
                }
              }}
              className="lc-btn"
            >
              {deleteMut.isPending ? 'Deleting...' : 'Delete'}
            </button>
          )}
        </div>
        {deleteMut.error && (
          <p className="mt-1 text-[12px] text-[#f87171]">
            {(deleteMut.error as Error).message}
          </p>
        )}
        <p className="mt-1 text-[12px] text-[#999999]">
          <StateBadge state={job.state} />
          {' | '}
          <span>{formatSeconds(total)} elapsed</span>
          {job.preset && (
            <>
              {' | '}
              <span>preset: {job.preset}</span>
            </>
          )}
          {' | '}
          <span>engine: {job.engine || 'logoscarto'}</span>
          {job.engine === 'odm' && job.odm && (
            <>
              {' | '}
              <span
                title={`Feature: ${job.odm.feature_quality}, PC: ${job.odm.pc_quality}, Mesh size: ${job.odm.mesh_size}, Octree depth: ${job.odm.mesh_octree_depth}`}
              >
                odm: {job.odm.feature_quality}/{job.odm.pc_quality} ·{' '}
                {job.odm.mesh_size ? `${Math.round(job.odm.mesh_size / 1000)}k` : ''} · d
                {job.odm.mesh_octree_depth}
              </span>
            </>
          )}
        </p>
      </div>

      {unscaled && (
        <div className="border-l-2 border-[#ffb300] pl-3 text-[13px] text-[#fde68a]">
          {scale.reason}
        </div>
      )}

      <Panel title="Progress">
        <ProgressBar value={job.progress} />
        {job.message && (
          <p className="mt-1.5 font-mono text-[12px] text-[#999999]">{job.message}</p>
        )}

        {job.warnings.length > 0 && (
          <ul className="mt-3 list-disc space-y-1 pl-5 text-[12px] text-[#fde68a]">
            {job.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        )}

        {job.state === 'failed' && (
          <div className="mt-3 border-l-2 border-[#f87171] pl-3">
            <p className="text-[13px] font-bold text-[#f87171]">
              Failed at {job.stage}
            </p>
            <p className="mt-0.5 font-mono text-[12px] text-[#fca5a5]">
              {job.message}
            </p>
            <button
              type="button"
              onClick={() => logRef.current?.scrollIntoView({ behavior: 'smooth' })}
              className="mt-1.5 cursor-pointer border-0 bg-transparent p-0 text-[12px] text-[#ededed] underline underline-offset-2"
            >
              view log
            </button>
          </div>
        )}
      </Panel>

      <Panel title="Stages">
        <Stepper job={job} />
      </Panel>

      <ResultsTabs job={job} />

      <div ref={logRef}>
        <LogPanel jobId={job.job_id} active={active} />
      </div>
    </div>
  )
}
