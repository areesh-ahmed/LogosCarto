import { formatBytes } from '../lib/format'

export function FileDrop({
  label,
  accept, // e.g. ['.mp4', '.mov']
  maxBytes,
  file,
  onFile,
  error,
  optional,
}: {
  label: string
  accept: string[]
  maxBytes: number
  file: File | null
  onFile: (f: File | null, error?: string) => void
  error?: string
  optional?: boolean
}) {
  function validate(f: File): string | undefined {
    const ext = '.' + (f.name.split('.').pop() ?? '').toLowerCase()
    if (!accept.includes(ext)) return `${label}: expected ${accept.join(' / ')}, got ${ext}`
    if (f.size > maxBytes) return `${label}: ${formatBytes(f.size)} exceeds ${formatBytes(maxBytes)} limit`
    return undefined
  }

  function take(f: File | undefined | null) {
    if (!f) {
      onFile(null, undefined)
      return
    }
    const err = validate(f)
    onFile(err ? null : f, err)
  }

  const displayLabel = optional ? `${label} (optional)` : label

  return (
    <div>
      <label className="block">
        <span className="mb-1.5 block text-[14px] font-bold text-[#ededed]">
          {displayLabel}
        </span>
        <input
          type="file"
          accept={accept.join(',')}
          onChange={(e) => take(e.target.files?.[0])}
          className="block"
        />
      </label>
      <p className="mt-1 text-[12px] text-[#999999]">
        {file
          ? `${file.name} (${formatBytes(file.size)})`
          : `${accept.join(', ')} (max ${formatBytes(maxBytes)})`}
      </p>
      {error && <p className="mt-1 text-[12px] text-[#f87171]">{error}</p>}
    </div>
  )
}
