import type { JobDetail, ViewerMeta } from '../api/types'

export interface ScaleInfo {
  georeferenced: boolean
  /** never plain "m" for an unscaled or unconfirmed job — always says so. */
  unitsLabel: string
  reason: string
}

/**
 * Resolve georeferencing state from viewer meta first, then stage metrics
 * (`georef` for native pipeline, `normalize` for ODM). Defaults to `false`
 * until explicitly confirmed so unscaled or pending jobs never claim metres.
 */
export function scaleInfoFor(job: JobDetail, meta?: ViewerMeta | null): ScaleInfo {
  const georefStage = job.metrics?.stages?.georef as { georeferenced?: boolean } | undefined
  const normStage = job.metrics?.stages?.normalize as { georeferenced?: boolean } | undefined
  const known =
    meta?.georeferenced ?? georefStage?.georeferenced ?? normStage?.georeferenced
  const georeferenced = known === true
  const unitsLabel = meta?.units ?? (georeferenced ? 'm' : 'rel. units')
  const reason =
    known === false
      ? 'Not georeferenced — no GPS telemetry'
      : 'Georeferencing not confirmed yet'
  return { georeferenced, unitsLabel, reason }
}
