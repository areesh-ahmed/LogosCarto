import { SegmentedControl } from '../SegmentedControl'
import { Toggle } from '../Toggle'
import type { CameraViewPreset, ColorMode, DisplayMode, ViewState } from './types'

interface Props {
  view: ViewState
  onChange: (patch: Partial<ViewState>) => void
  onPreset?: (preset: CameraViewPreset) => void
  hasConfidence?: boolean
}

export function ViewControls({ view, onChange, onPreset, hasConfidence = true }: Props) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-start gap-x-6 gap-y-3">
        <SegmentedControl<DisplayMode>
          label="Show"
          value={view.display}
          onChange={(v) => onChange({ display: v })}
          options={[
            { value: 'cloud', label: 'Cloud' },
            { value: 'mesh', label: 'Mesh' },
            { value: 'both', label: 'Both' },
          ]}
        />

        <SegmentedControl<ColorMode>
          label="Colour"
          value={view.colorMode}
          onChange={(v) => onChange({ colorMode: v })}
          options={[
            { value: 'rgb', label: 'RGB' },
            {
              value: 'conf',
              label: 'Confidence',
              disabled: !hasConfidence,
              title: hasConfidence
                ? undefined
                : 'No confidence attribute present in this point cloud',
            },
            { value: 'height', label: 'Height' },
          ]}
        />
      </div>
      {!hasConfidence && (
        <p className="text-[12px] text-[#999999]">
          Confidence colouring unavailable: this point cloud has no per-point confidence data.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <label className="flex items-center gap-2 text-[13px] text-[#ededed]">
          <span className="font-bold">Point size</span>
          <input
            type="range"
            min={0.5}
            max={4}
            step={0.1}
            value={view.pointSize}
            onChange={(e) => onChange({ pointSize: Number(e.target.value) })}
            className="w-28"
          />
          <span className="w-7 font-mono text-[12px] text-[#999999]">
            {view.pointSize.toFixed(1)}
          </span>
        </label>

        <Toggle
          label="Trajectory"
          checked={view.showTrajectory}
          onChange={(v) => onChange({ showTrajectory: v })}
        />
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-1 text-[13px] font-bold text-[#ededed]">Camera</span>
        {(['fit', 'reset', 'top', 'front', 'side'] as const).map((preset) => (
          <button
            key={preset}
            type="button"
            onClick={() => onPreset?.(preset)}
            className="lc-btn !px-2.5 !py-0.5 text-[12px] capitalize"
          >
            {preset}
          </button>
        ))}
      </div>
    </div>
  )
}
