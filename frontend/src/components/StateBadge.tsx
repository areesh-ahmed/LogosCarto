import type { JobState } from '../api/types'

const STYLES: Record<JobState, string> = {
  queued: 'text-[#999999]',
  running: 'text-[#ededed]',
  done: 'text-[#86efac]',
  failed: 'text-[#f87171]',
}

export function StateBadge({ state }: { state: JobState }) {
  return (
    <span className={`inline-flex items-center gap-1.5 font-mono text-[12px] ${STYLES[state]}`}>
      {state === 'running' && (
        <span className="gr-pulse inline-block h-1.5 w-1.5 rounded-full bg-current" />
      )}
      {state}
    </span>
  )
}
