import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { ProgressBar } from '../components/ProgressBar'
import { StateBadge } from '../components/StateBadge'
import { elapsedSeconds, formatSeconds, relativeTime } from '../lib/format'

export function JobsList() {
  const { data, isLoading, error } = useQuery({
    queryKey: ['jobs'],
    queryFn: () => api.listJobs(),
    refetchInterval: 3000,
  })

  return (
    <div className="space-y-4">
      <div className="flex items-baseline justify-between">
        <h1 className="text-[22px] font-bold tracking-tight text-[#ededed]">Jobs</h1>
        <span className="text-[12px] text-[#999999]">auto-refresh 3 s</span>
      </div>

      {isLoading ? (
        <p className="text-[13px] text-[#999999]">loading...</p>
      ) : error ? (
        <p className="text-[13px] text-[#f87171]">
          failed to load jobs: {(error as Error).message}
        </p>
      ) : !data || data.length === 0 ? (
        <p className="text-[13px] text-[#999999]">
          no jobs yet —{' '}
          <Link to="/new" className="text-[#ededed] underline underline-offset-2">
            create one
          </Link>
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-[13px]">
            <thead className="text-[12px] text-[#999999]">
              <tr className="border-b border-[#444444]">
                <th className="py-2 pr-3 font-bold">Job</th>
                <th className="py-2 pr-3 font-bold">State</th>
                <th className="py-2 pr-3 font-bold">Stage</th>
                <th className="py-2 pr-3 font-bold">Progress</th>
                <th className="py-2 pr-3 font-bold">Created</th>
                <th className="py-2 pr-3 font-bold">Updated</th>
                <th className="py-2 font-bold">Total</th>
              </tr>
            </thead>
            <tbody>
              {data.map((job) => {
                const running = job.state === 'queued' || job.state === 'running'
                const total = running
                  ? elapsedSeconds(job.created_at)
                  : elapsedSeconds(job.created_at, job.updated_at)
                return (
                  <tr
                    key={job.job_id}
                    className="border-b border-[#2a2a2a] hover:bg-[#1a1a1a]"
                  >
                    <td className="py-2 pr-3">
                      <Link
                        to={`/jobs/${job.job_id}`}
                        className="font-mono text-[#ededed] underline underline-offset-2 hover:text-white"
                      >
                        {job.job_id}
                      </Link>
                    </td>
                    <td className="py-2 pr-3">
                      <StateBadge state={job.state} />
                    </td>
                    <td className="py-2 pr-3 text-[#d4d4d4]">{job.stage}</td>
                    <td className="py-2 pr-3">
                      <div className="flex items-center gap-2">
                        <ProgressBar value={job.progress} className="w-20" />
                        <span className="font-mono text-[12px] text-[#999999]">
                          {Math.round((job.progress || 0) * 100)}%
                        </span>
                      </div>
                    </td>
                    <td className="py-2 pr-3 text-[#999999]">
                      {relativeTime(job.created_at)}
                    </td>
                    <td className="py-2 pr-3 text-[#999999]">
                      {relativeTime(job.updated_at)}
                    </td>
                    <td className="py-2 font-mono text-[#d4d4d4]">
                      {formatSeconds(total)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
