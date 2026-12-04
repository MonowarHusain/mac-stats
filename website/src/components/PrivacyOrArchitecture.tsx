import { ExternalLink, EyeOff, Lock, ServerCrash } from 'lucide-react'

const PRIVACY_CARDS = [
  {
    icon: Lock,
    title: '127.0.0.1 Only & Host-Header Guard',
    body: 'ThreadingHTTPServer binds strictly to loopback and rejects non-localhost Host headers with 403 Forbidden to block DNS-rebinding attacks.',
  },
  {
    icon: EyeOff,
    title: 'Zero Permissions / No Location Services',
    body: 'Never queries Wi-Fi SSIDs, BSSIDs, Bluetooth hardware MAC addresses, or WAN IP endpoints—zero macOS privacy prompts.',
  },
  {
    icon: ServerCrash,
    title: 'Name-Only Process Inspection',
    body: 'Reads process name, PID, CPU %, and RSS only via psutil without touching cmdline arguments, keeping secrets and tokens untouched.',
  },
]

const COMPARISON_ROWS = [
  ['Price & License', 'Free · MIT', 'Free · MIT', '$11.99 · Closed Source'],
  ['Real Memory (phys_footprint)', '~49 MB', '~185 MB', '~120+ MB'],
  ['Idle CPU', '0.0%', '~3–5%', '~1–2%'],
  ['Network Privacy', '100% Air-Gapped · Zero Outbound', 'Update & Public IP APIs', 'License / Update / Weather'],
  ['macOS Permissions', 'Zero · No Location Services', 'Location Services for Wi-Fi', 'Background Helper'],
  ['Local JSON API', 'Built-in 127.0.0.1:4598 /api/stats', 'None (Cloud Remote)', 'None'],
]

export function PrivacyOrArchitecture() {
  return (
    <section id="privacy" className="mx-auto max-w-6xl px-5 py-14">
      <div className="mb-10 text-center">
        <h2 className="text-2xl font-bold tracking-tight text-[#1D1D1F] sm:text-3xl dark:text-[#F5F5F7]">
          Privacy Architecture &amp; Comparison
        </h2>
        <p className="mx-auto mt-2 max-w-2xl text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
          Auditable in a single Python file with zero third-party telemetry SDKs.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {PRIVACY_CARDS.map((card) => {
          const Icon = card.icon
          return (
            <div
              key={card.title}
              className="flex flex-col justify-between rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]"
            >
              <div>
                <div className="mb-3 inline-flex h-9 w-9 items-center justify-center rounded-xl bg-[#007AFF]/12 text-[#007AFF]">
                  <Icon className="h-4 w-4" />
                </div>
                <h3 className="text-base font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">{card.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-[#6E6E73] dark:text-[#A1A1A6]">{card.body}</p>
              </div>
              <div className="mt-4 flex gap-4 text-xs font-medium">
                <a
                  href="https://github.com/MonowarHusain/mac-stats/blob/main/monitor.py"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-[#007AFF] hover:underline"
                >
                  <span>monitor.py</span>
                  <ExternalLink className="h-3 w-3" />
                </a>
                <a
                  href="https://github.com/MonowarHusain/mac-stats/blob/main/SECURITY.md"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-[#007AFF] hover:underline"
                >
                  <span>SECURITY.md</span>
                  <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            </div>
          )
        })}
      </div>

      <div className="mt-6 overflow-hidden rounded-2xl border border-black/[0.08] bg-white shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-black/[0.08] text-xs font-semibold uppercase tracking-wide text-[#6E6E73] dark:border-white/[0.10] dark:text-[#A1A1A6]">
                <th className="px-5 py-3.5">Metric</th>
                <th className="px-5 py-3.5 text-[#1D1D1F] dark:text-[#F5F5F7]">mac-stats (v1.1.0)</th>
                <th className="px-5 py-3.5">exelban/stats</th>
                <th className="px-5 py-3.5">iStat Menus 7</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-black/[0.06] dark:divide-white/[0.08]">
              {COMPARISON_ROWS.map(([metric, macStatsVal, exelbanVal, istatVal]) => (
                <tr key={metric}>
                  <td className="px-5 py-3.5 font-medium text-[#1D1D1F] dark:text-[#F5F5F7]">{metric}</td>
                  <td className="font-mono-tabular px-5 py-3.5 font-semibold text-[#248A3D] dark:text-[#34C759]">
                    {macStatsVal}
                  </td>
                  <td className="font-mono-tabular px-5 py-3.5 text-[#6E6E73] dark:text-[#A1A1A6]">{exelbanVal}</td>
                  <td className="font-mono-tabular px-5 py-3.5 text-[#6E6E73] dark:text-[#A1A1A6]">{istatVal}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  )
}
