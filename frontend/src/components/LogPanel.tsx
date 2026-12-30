import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { api } from '../api/client'
import { Panel } from './Panel'

export function LogPanel({
  jobId,
  active,
  tail = 200,
}: {
  jobId: string
  active: boolean
  tail?: number
}) {
  const { data } = useQuery({
    queryKey: ['log', jobId],
    queryFn: () => api.getLog(jobId, tail),
    refetchInterval: active ? 1500 : false,
  })

  const preRef = useRef<HTMLPreElement>(null)
  useEffect(() => {
    const el = preRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [data])

  return (
    <Panel
      title="Log"
      right={<span className="font-mono text-[12px] text-[#999999]">tail {tail}</span>}
    >
      <pre
        ref={preRef}
        className="max-h-72 overflow-auto whitespace-pre-wrap break-words border border-[#333333] bg-[#181818] p-2.5 font-mono text-[12px] leading-relaxed text-[#cfcfcf]"
      >
        {data || 'no log output yet'}
      </pre>
    </Panel>
  )
}
