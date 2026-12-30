import { useId } from 'react'

export interface SegOption<T extends string> {
  value: T
  label: string
  hint?: string
}

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  label,
}: {
  options: SegOption<T>[]
  value: T
  onChange: (v: T) => void
  label?: string
}) {
  const groupName = useId()
  const active = options.find((o) => o.value === value)
  return (
    <fieldset className="m-0 border-0 p-0">
      {label && (
        <legend className="mb-1.5 block p-0 text-[14px] font-bold text-[#ededed]">
          {label}
        </legend>
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        {options.map((o) => (
          <label
            key={o.value}
            className="inline-flex cursor-pointer items-center gap-1.5 text-[13px] text-[#ededed]"
          >
            <input
              type="radio"
              name={groupName}
              value={o.value}
              checked={o.value === value}
              onChange={() => onChange(o.value)}
            />
            <span>{o.label}</span>
          </label>
        ))}
      </div>
      {active?.hint && (
        <p className="mt-1 text-[12px] text-[#999999]">{active.hint}</p>
      )}
    </fieldset>
  )
}
