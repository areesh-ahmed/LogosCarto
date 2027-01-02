import type {
  CreateJobInput,
  FileEntry,
  HealthInfo,
  JobDetail,
  JobStatus,
  ViewerMeta,
} from './types'

export interface Api {
  getHealth(): Promise<HealthInfo>
  listJobs(): Promise<JobStatus[]>
  getJob(id: string): Promise<JobDetail>
  createJob(
    input: CreateJobInput,
    onUploadProgress?: (fraction: number) => void,
  ): Promise<{ job_id: string }>
  cancelJob(id: string): Promise<void>
  deleteJob(id: string): Promise<void>
  getLog(id: string, tail?: number): Promise<string>
  getFiles(id: string): Promise<FileEntry[]>
  /** Load web/meta.json; mocks synthesise a procedural site when no files exist. */
  prepareViewer(jobId: string): Promise<ViewerMeta>
  /** URL for a file under a job's outputs/ (path relative to outputs/). */
  fileUrl(jobId: string, path: string): string
  /** URL for a file under a job's report/. */
  reportUrl(jobId: string, path: string): string
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

const API_KEY = (import.meta.env.VITE_API_KEY as string | undefined)?.trim() || ''

function authHeaders(): Record<string, string> {
  return API_KEY ? { 'X-API-Key': API_KEY } : {}
}

async function j<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = (await res.json()) as { detail?: string }
      if (body?.detail) detail = body.detail
    } catch {
      // non-JSON error body
    }
    throw new ApiError(res.status, detail)
  }
  return (await res.json()) as T
}

const jobPath = (id: string) => `/api/jobs/${encodeURIComponent(id)}`

const realApi: Api = {
  async getHealth() {
    return j<HealthInfo>(await fetch('/api/health', { headers: authHeaders() }))
  },

  async listJobs() {
    return j<JobStatus[]>(await fetch('/api/jobs', { headers: authHeaders() }))
  },

  async getJob(id) {
    return j<JobDetail>(await fetch(jobPath(id), { headers: authHeaders() }))
  },

  createJob(input, onUploadProgress) {
    // multipart via XHR so we get upload progress; field names == CreateJobInput keys.
    return new Promise((resolve, reject) => {
      const form = new FormData()
      form.append('video', input.video)
      if (input.telemetry) form.append('telemetry', input.telemetry)
      form.append('preset', input.preset)
      form.append('engine', input.engine || 'logoscarto')
      form.append('mask_dynamic', String(input.mask_dynamic))
      form.append('telemetry_offset_s', String(input.telemetry_offset_s))
      if (input.assumed_altitude_m != null) {
        form.append('assumed_altitude_m', String(input.assumed_altitude_m))
      }
      if (input.hfov_deg != null) {
        form.append('hfov_deg', String(input.hfov_deg))
      }
      if (input.odm?.feature_quality) {
        form.append('odm_feature_quality', input.odm.feature_quality)
      }
      if (input.odm?.pc_quality) {
        form.append('odm_pc_quality', input.odm.pc_quality)
      }
      if (input.odm?.mesh_size != null) {
        form.append('odm_mesh_size', String(input.odm.mesh_size))
      }
      if (input.odm?.mesh_octree_depth != null) {
        form.append('odm_mesh_octree_depth', String(input.odm.mesh_octree_depth))
      }

      const xhr = new XMLHttpRequest()
      xhr.open('POST', '/api/jobs')
      if (API_KEY) xhr.setRequestHeader('X-API-Key', API_KEY)
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onUploadProgress) {
          onUploadProgress(e.loaded / e.total)
        }
      }
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText) as { job_id: string })
          } catch {
            reject(new ApiError(xhr.status, 'malformed job response'))
          }
        } else {
          let detail = xhr.statusText || 'upload failed'
          try {
            const body = JSON.parse(xhr.responseText) as { detail?: string }
            if (body?.detail) detail = body.detail
          } catch {
            // non-JSON error body
          }
          reject(new ApiError(xhr.status, detail))
        }
      }
      xhr.onerror = () => reject(new ApiError(0, 'network error during upload'))
      xhr.send(form)
    })
  },

  async cancelJob(id) {
    const res = await fetch(`${jobPath(id)}/cancel`, {
      method: 'POST',
      headers: authHeaders(),
    })
    if (!res.ok) throw new ApiError(res.status, res.statusText || 'cancel failed')
  },

  async deleteJob(id) {
    const res = await fetch(jobPath(id), {
      method: 'DELETE',
      headers: authHeaders(),
    })
    if (!res.ok) throw new ApiError(res.status, res.statusText || 'delete failed')
  },

  async getLog(id, tail = 200) {
    const res = await fetch(`${jobPath(id)}/log?tail=${tail}`, {
      headers: authHeaders(),
    })
    if (!res.ok) throw new ApiError(res.status, res.statusText)
    return res.text()
  },

  async getFiles(id) {
    return j<FileEntry[]>(await fetch(`${jobPath(id)}/files`, { headers: authHeaders() }))
  },

  async prepareViewer(id) {
    return j<ViewerMeta>(
      await fetch(`${jobPath(id)}/files/web/meta.json`, { headers: authHeaders() }),
    )
  },

  fileUrl(id, path) {
    return `${jobPath(id)}/files/${path.replace(/^\/+/, '')}`
  },

  reportUrl(id, path) {
    return `${jobPath(id)}/report/${path.replace(/^\/+/, '')}`
  },
}

// "0" in .env.development and .env.production, so `npm run dev` talks to the
// real backend by default; `npm run dev:mock` runs with --mode mock
// (.env.mock sets it to "1"). realApi never falls back to mockApi — errors
// always surface as UI errors instead of silently swapping data sources.
export const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === '1'

// Lazily load mock.ts only in mock mode so production builds neither bundle
// mock data nor start the mock ticker interval.
let _loadedMock: Api | null = null
let _mockApiP: Promise<Api> | null = null
function loadMockApi(): Promise<Api> {
  _mockApiP ??= import('./mock').then((m) => {
    _loadedMock = m.mockApi
    return m.mockApi
  })
  return _mockApiP
}

const lazyMockApi: Api = {
  getHealth: () => loadMockApi().then((m) => m.getHealth()),
  listJobs: () => loadMockApi().then((m) => m.listJobs()),
  getJob: (id) => loadMockApi().then((m) => m.getJob(id)),
  createJob: (input, onUploadProgress) =>
    loadMockApi().then((m) => m.createJob(input, onUploadProgress)),
  cancelJob: (id) => loadMockApi().then((m) => m.cancelJob(id)),
  deleteJob: (id) => loadMockApi().then((m) => m.deleteJob(id)),
  getLog: (id, tail) => loadMockApi().then((m) => m.getLog(id, tail)),
  getFiles: (id) => loadMockApi().then((m) => m.getFiles(id)),
  prepareViewer: (id) => loadMockApi().then((m) => m.prepareViewer(id)),
  fileUrl: (id, path) =>
    _loadedMock
      ? _loadedMock.fileUrl(id, path)
      : `/mock/${id}/${path.replace(/^\/+/, '')}`,
  reportUrl: (id, path) =>
    _loadedMock
      ? _loadedMock.reportUrl(id, path)
      : `/mock/${id}/report/${path.replace(/^\/+/, '')}`,
}

export const api: Api = USE_MOCKS ? lazyMockApi : realApi
