export function Toggle({
  checked,
  onChange,
  label,
  hint,
  sectionLabel,
}: {
  checked: boolean
  onChange: (v: boolean) => void
  label: string
  hint?: string
  sectionLabel?: string
}) {
  return (
    <div>
      {sectionLabel && (
        <div className="mb-1.5 text-[14px] font-bold text-[#ededed]">
          {sectionLabel}
        </div>
      )}
      <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] text-[#ededed]">
        <input
          type="checkbox"
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
        />
        <span>{label}</span>
      </label>
      {hint && <p className="mt-1 text-[12px] text-[#999999]">{hint}</p>}
    </div>
  )
}
