import { Activity, BatteryCharging, Cpu, LayoutDashboard } from 'lucide-react'

export function FeatureGrid() {
  return (
    <section id="features" className="mx-auto max-w-6xl px-5 py-14">
      <div className="mb-10 text-center">
        <h2 className="text-2xl font-bold tracking-tight text-[#1D1D1F] sm:text-3xl dark:text-[#F5F5F7]">
          Utilitarian Engineering. Zero Bloat.
        </h2>
        <p className="mx-auto mt-2 max-w-2xl text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
          Built to run all day on Apple Silicon with Cocoa autorelease drainage and split-cadence background collectors.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {/* Card 1 */}
        <div className="rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
          <div className="mb-4 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-[#34C759]/12 text-[#34C759]">
            <Activity className="h-5 w-5" />
          </div>
          <h3 className="text-lg font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
            3.8× Lighter Real Memory
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-[#6E6E73] dark:text-[#A1A1A6]">
            Measured via macOS <code className="font-mono-tabular text-xs">footprint</code>: ~49 MB{' '}
            <code className="font-mono-tabular text-xs">phys_footprint</code> and 0.0% idle CPU vs. ~185 MB for{' '}
            <code className="font-mono-tabular text-xs">exelban/stats</code>.
          </p>
          <div className="font-mono-tabular mt-5 space-y-2.5 text-xs">
            <div>
              <div className="mb-1 flex justify-between">
                <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">mac-stats (v1.1.0)</span>
                <span className="font-semibold text-[#34C759]">~49 MB</span>
              </div>
              <div className="h-2.5 overflow-hidden rounded-full bg-black/[0.06] dark:bg-white/[0.08]">
                <div className="h-full w-[26.5%] rounded-full bg-[#34C759]" />
              </div>
            </div>
            <div>
              <div className="mb-1 flex justify-between text-[#6E6E73] dark:text-[#A1A1A6]">
                <span>exelban/stats</span>
                <span>~185 MB</span>
              </div>
              <div className="h-2.5 overflow-hidden rounded-full bg-black/[0.06] dark:bg-white/[0.08]">
                <div className="h-full w-full rounded-full bg-[#FF9500]/80" />
              </div>
            </div>
          </div>
        </div>

        {/* Card 2 */}
        <div className="rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
          <div className="mb-4 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-[#007AFF]/12 text-[#007AFF]">
            <BatteryCharging className="h-5 w-5" />
          </div>
          <h3 className="text-lg font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
            Notch-Safe Pill &amp; Live +W / -W Flow
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-[#6E6E73] dark:text-[#A1A1A6]">
            One unified ticker with signed battery gain (<code className="font-mono-tabular text-xs">+24.5W</code>) or
            drain (<code className="font-mono-tabular text-xs">-8.2W</code>) visible by default, paired with native{' '}
            <code className="font-mono-tabular text-xs">NSMenu</code> cascading side panels updated live via{' '}
            <code className="font-mono-tabular text-xs">NSRunLoopCommonModes</code>.
          </p>
        </div>

        {/* Card 3 */}
        <div className="rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
          <div className="mb-4 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-[#007AFF]/12 text-[#007AFF]">
            <LayoutDashboard className="h-5 w-5" />
          </div>
          <h3 className="text-lg font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
            Full Local Dashboard &amp; /api/stats
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-[#6E6E73] dark:text-[#A1A1A6]">
            Hardened <code className="font-mono-tabular text-xs">127.0.0.1:4598</code> web dashboard with 365-day
            SQLite WAL peak history (<code className="font-mono-tabular text-xs">~/.mac-stats/history.db</code>) and a{' '}
            <code className="font-mono-tabular text-xs">curl</code>-ready JSON API for scripts, tmux, and Raycast.
          </p>
        </div>

        {/* Card 4 */}
        <div className="rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
          <div className="mb-4 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-[#FF9500]/12 text-[#FF9500]">
            <Cpu className="h-5 w-5" />
          </div>
          <h3 className="text-lg font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
            Activity Monitor-Calibrated Telemetry
          </h3>
          <p className="mt-2 text-sm leading-relaxed text-[#6E6E73] dark:text-[#A1A1A6]">
            <code className="font-mono-tabular text-xs">vm_stat</code> RAM accuracy (App, Wired, Compressed, Free),
            Apple Silicon GPU (<code className="font-mono-tabular text-xs">IOAccelerator</code>), multi-volume disk
            IOPS, Bluetooth device batteries, and DST-safe World Clocks.
          </p>
        </div>
      </div>
    </section>
  )
}
