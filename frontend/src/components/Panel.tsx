import type { ReactNode } from 'react'

export function Panel({
  title,
  right,
  children,
  className = '',
}: {
  title?: ReactNode
  right?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section className={`border-t border-[#333333] pt-4 ${className}`}>
      {(title || right) && (
        <header className="mb-2.5 flex items-baseline justify-between gap-2">
          <h2 className="text-[14px] font-bold text-[#ededed]">
            {title}
          </h2>
          {right}
        </header>
      )}
      <div>{children}</div>
    </section>
  )
}
