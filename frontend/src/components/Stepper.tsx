import type { JobDetail, Metrics, StageName } from '../api/types'
import { ODM_STAGE_NAMES, STAGE_NAMES } from '../api/types'
import { formatInt, formatMeters, formatPct, formatSeconds } from '../lib/format'
import { mnum, stageMetric } from '../lib/metrics'

type StepStatus = 'pending' | 'running' | 'done' | 'failed' | 'skipped'

const MARK: Record<StepStatus, string> = {
  pending: '○',
  running: '●',
  done: '✓',
  failed: '✗',
  skipped: '–',
}

const MARK_COLOR: Record<StepStatus, string> = {
  pending: 'text-[#666666]',
  running: 'text-[#ededed] gr-pulse',
  done: 'text-[#86efac]',
  failed: 'text-[#f87171]',
  skipped: 'text-[#777777]',
}

function keyMetric(stage: StageName, metrics: Metrics | undefined): string | null {
  const m = stageMetric(metrics, stage)
  if (!m) return null
  switch (stage) {
    case 'keyframes': {
      const v = mnum(m, 'keyframes')
      return v == null ? null : `${formatInt(v)} keyframes`
    }
    case 'masking': {
      const v = mnum(m, 'masked_pct_mean')
      return v == null ? null : `${formatPct(v)} masked`
    }
    case 'sfm': {
      const v = mnum(m, 'registered_pct')
      return v == null ? null : `${formatPct(v)} registered`
    }
    case 'georef': {
      const v = mnum(m, 'holdout_rmse_h')
      return v == null ? null : `${formatMeters(v)} holdout RMSEh`
    }
    case 'dense': {
      const v = mnum(m, 'points')
      return v == null ? null : `${formatInt(v)} points`
    }
    case 'odm': {
      const v = mnum(m, 'images')
      return v == null ? null : `${formatInt(v)} images`
    }
    case 'normalize': {
      const v = mnum(m, 'points')
      return v == null ? null : `${formatInt(v)} points`
    }
    default:
      return null
  }
}

function statusFor(job: JobDetail, i: number, curIdx: number, stages: StageName[]): StepStatus {
  let s: StepStatus
  if (job.state === 'done') {
    s = 'done'
  } else if (job.state === 'failed') {
    s = i < curIdx ? 'done' : i === curIdx ? 'failed' : 'pending'
  } else {
    s = i < curIdx ? 'done' : i === curIdx && job.state === 'running' ? 'running' : 'pending'
  }
  if (s === 'done' && !stageMetric(job.metrics, stages[i])) s = 'skipped'
  return s
}

export function Stepper({ job }: { job: JobDetail }) {
  const stages = job.engine === 'odm' ? ODM_STAGE_NAMES : STAGE_NAMES
  const curIdx = Math.max(0, stages.indexOf(job.stage))
  return (
    <table className="w-full border-collapse text-[13px]">
      <tbody>
        {stages.map((stage, i) => {
          const status = statusFor(job, i, curIdx, stages)
          const m = stageMetric(job.metrics, stage)
          const secs = mnum(m, 'seconds')
          const km = status === 'done' ? keyMetric(stage, job.metrics) : null
          return (
            <tr key={stage} className="border-b border-[#242424] last:border-b-0">
              <td className={`w-6 py-1 font-mono text-[12px] ${MARK_COLOR[status]}`}>
                {MARK[status]}
              </td>
              <td
                className={`py-1 pr-3 ${
                  status === 'pending'
                    ? 'text-[#777777]'
                    : status === 'failed'
                      ? 'text-[#f87171]'
                      : 'text-[#ededed]'
                }`}
              >
                {stage}
              </td>
              <td className="py-1 pr-3 font-mono text-[12px] text-[#999999]">
                {km ?? ''}
              </td>
              <td className="py-1 text-right font-mono text-[12px] text-[#999999]">
                {status === 'running'
                  ? '...'
                  : status === 'skipped'
                    ? 'skipped'
                    : status === 'done' || status === 'failed'
                      ? formatSeconds(secs)
                      : ''}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}
