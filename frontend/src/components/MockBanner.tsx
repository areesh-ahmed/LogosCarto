import { USE_MOCKS } from '../api/client'

export function MockBanner() {
  if (!USE_MOCKS) return null
  return (
    <div className="w-full bg-[#ffb300] px-4 py-1 text-center text-[13px] text-black">
      MOCK DATA: backend not used
    </div>
  )
}
