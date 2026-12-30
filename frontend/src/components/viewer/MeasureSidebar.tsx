import { useState } from 'react'
import type { Measurement } from '../../lib/measure'

interface Props {
  items: Measurement[]
  onDelete: (id: string) => void
}

function CopyButton({ item }: { item: Measurement }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      onClick={() => {
        const text = item.detail.map(([k, v]) => `${k}: ${v}`).join('\n')
        void navigator.clipboard?.writeText(text)
        setCopied(true)
        setTimeout(() => setCopied(false), 1200)
      }}
      className="cursor-pointer border-0 bg-transparent p-0 text-[11px] text-[#999999] underline underline-offset-2 hover:text-[#ededed]"
    >
      {copied ? 'copied' : 'copy'}
    </button>
  )
}

export function MeasureSidebar({ items, onDelete }: Props) {
  return (
    <div className="flex h-full flex-col border border-[#333333] bg-[#181818]">
      <div className="border-b border-[#333333] px-2.5 py-1.5 text-[12px] font-bold text-[#ededed]">
        Measurements ({items.length})
      </div>
      <div className="flex-1 space-y-2 overflow-y-auto p-2">
        {items.length === 0 ? (
          <p className="text-[12px] text-[#999999]">nothing measured yet</p>
        ) : (
          items.map((m) => (
            <div key={m.id} className="border-b border-[#2a2a2a] pb-2">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-[12px] font-bold text-[#ededed]">{m.label}</span>
                <span className="flex shrink-0 items-center gap-2">
                  <CopyButton item={m} />
                  <button
                    type="button"
                    onClick={() => onDelete(m.id)}
                    className="cursor-pointer border-0 bg-transparent p-0 text-[11px] text-[#999999] hover:text-[#f87171]"
                  >
                    ✕
                  </button>
                </span>
              </div>
              <dl className="mt-1 space-y-0.5">
                {m.detail.map(([k, v]) => (
                  <div key={k} className="flex justify-between gap-2 font-mono text-[11px]">
                    <dt className="text-[#999999]">{k}</dt>
                    <dd className="text-right text-[#ededed]">{v}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))
        )}
      </div>
    </div>
  )
}
