import { Link, Outlet, useLocation } from 'react-router-dom'
import { HealthChip } from './HealthChip'
import { MockBanner } from './MockBanner'

export function AppLayout() {
  const { pathname } = useLocation()
  return (
    <div className="min-h-screen bg-[#121212] text-[#ededed]">
      <MockBanner />
      <div className="mx-auto max-w-[720px] px-4">
        <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-[#333333] py-3.5">
          <Link to="/" className="inline-flex items-center gap-2 text-[14px] font-bold text-[#ededed] no-underline hover:underline">
            <img src="/favicon.svg" alt="" className="h-[18px] w-[18px] shrink-0" />
            <span>LogosCarto</span>
          </Link>
          <div className="flex flex-wrap items-baseline gap-3">
            <HealthChip />
            {pathname !== '/new' && (
              <Link
                to="/new"
                className="text-[12px] text-[#ededed] underline underline-offset-2 hover:text-[#ffffff]"
              >
                New job
              </Link>
            )}
          </div>
        </header>
        <main className="py-6">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
