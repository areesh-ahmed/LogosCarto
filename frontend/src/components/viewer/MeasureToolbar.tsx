import { TOOL_HINT, type MeasureTool } from '../../lib/measure'

interface Props {
  tool: MeasureTool | null
  onTool: (t: MeasureTool | null) => void
  canClose: boolean
  onClose: () => void
  onClear: () => void
  count: number
}

const TOOLS: { id: MeasureTool; label: string }[] = [
  { id: 'distance', label: 'Distance' },
  { id: 'area', label: 'Area' },
  { id: 'height', label: 'Height' },
  { id: 'inspect', label: 'Inspect' },
]

export function MeasureToolbar({
  tool,
  onTool,
  canClose,
  onClose,
  onClear,
  count,
}: Props) {
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {TOOLS.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => onTool(tool === t.id ? null : t.id)}
            className={`lc-btn !px-2.5 !py-0.5 text-[12px] ${
              tool === t.id ? '!border-[#ededed] !bg-[#444444]' : ''
            }`}
          >
            {t.label}
          </button>
        ))}

        {tool === 'area' && (
          <button
            type="button"
            disabled={!canClose}
            onClick={onClose}
            className="lc-btn !px-2.5 !py-0.5 text-[12px]"
          >
            Close polygon
          </button>
        )}

        <button
          type="button"
          disabled={count === 0}
          onClick={onClear}
          className="lc-btn ml-auto !px-2.5 !py-0.5 text-[12px]"
        >
          Clear all
        </button>
      </div>

      <p className="text-[12px] text-[#999999]">
        {tool ? TOOL_HINT[tool] : 'pick a tool · Esc cancels current · Enter closes area'}
      </p>
    </div>
  )
}
