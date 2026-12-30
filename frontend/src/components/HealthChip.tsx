import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'

export function HealthChip() {
  const { data, isError } = useQuery({
    queryKey: ['health'],
    queryFn: () => api.getHealth(),
    refetchInterval: 10_000,
    staleTime: 5_000,
  })

  if (isError || !data) {
    return (
      <span className="text-[12px] text-[#f87171]">
        API unreachable
      </span>
    )
  }

  const colmapOk = data.colmap.available && data.colmap.cuda
  return (
    <span className="text-[12px] text-[#999999]">
      <span title={data.gpu_name}>{data.gpu_name || 'no GPU'}</span>
      {' | '}
      <span>COLMAP CUDA {colmapOk ? '✓' : '✗'}</span>
      {' | '}
      <span>queue {data.queue_len}</span>
    </span>
  )
}
