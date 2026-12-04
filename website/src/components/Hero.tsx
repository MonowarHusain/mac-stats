import { Download, Github, ShieldCheck } from 'lucide-react'
import { useLatestRelease } from '../release'

const TRUST_ITEMS = [
  '~49 MB phys_footprint',
  '0.0% Idle CPU',
  '100% Air-Gapped',
  'Zero Permissions',
]

export function Hero() {
  const release = useLatestRelease()

  return (
    <section id="top" className="mx-auto max-w-5xl px-5 pb-14 pt-16 text-center md:pt-20">
      <div className="mb-6 inline-flex items-center gap-2 rounded-full border border-black/[0.08] bg-white px-3.5 py-1 text-xs font-medium text-[#6E6E73] shadow-xs dark:border-white/[0.10] dark:bg-[#141417] dark:text-[#A1A1A6]">
        <span className="h-2 w-2 rounded-full bg-[#34C759]" />
        <span className="font-mono-tabular">macOS Apple Silicon · ~49 MB Footprint · MIT · {release.tag}</span>
      </div>

      <h1 className="mx-auto max-w-4xl text-4xl font-bold tracking-[-0.035em] text-[#1D1D1F] sm:text-5xl md:text-6xl dark:text-[#F5F5F7]">
        Air-gapped macOS telemetry. ~49 MB real memory. Zero cloud calls.
      </h1>

      <p className="mx-auto mt-5 max-w-3xl text-base leading-relaxed text-[#6E6E73] sm:text-lg dark:text-[#A1A1A6]">
        A notch-safe macOS menu bar monitor with live signed battery wattage (
        <code className="font-mono-tabular text-sm text-[#1D1D1F] dark:text-[#F5F5F7]">+W/-W</code>),
        cascading side detail panels, and a hardened local web dashboard at{' '}
        <code className="font-mono-tabular text-sm text-[#1D1D1F] dark:text-[#F5F5F7]">127.0.0.1:4598</code>.
        Built to stay 3.8× lighter than <code className="font-mono-tabular text-sm">exelban/stats</code> with
        zero permissions or outbound requests.
      </p>

      <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
        <a
          href={release.dmgUrl}
          className="inline-flex items-center gap-2 rounded-full bg-[#007AFF] px-6 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-[#0066D6]"
        >
          <Download className="h-4 w-4" />
          <span>Download MacStats (.dmg)</span>
          <span className="font-mono-tabular rounded-full bg-white/20 px-2 py-0.5 text-[11px]">
            {release.tag}
          </span>
        </a>

        <a
          href="https://github.com/MonowarHusain/mac-stats"
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-2 rounded-full border border-black/[0.10] bg-white px-6 py-3 text-sm font-semibold text-[#1D1D1F] shadow-xs transition hover:border-black/25 dark:border-white/[0.12] dark:bg-[#141417] dark:text-[#F5F5F7] dark:hover:border-white/25"
        >
          <Github className="h-4 w-4" />
          <span>View Source on GitHub</span>
        </a>
      </div>

      <div className="mt-8 flex flex-wrap items-center justify-center gap-x-5 gap-y-2 text-xs font-medium text-[#6E6E73] dark:text-[#A1A1A6]">
        {TRUST_ITEMS.map((item) => (
          <span key={item} className="inline-flex items-center gap-1.5 font-mono-tabular">
            <ShieldCheck className="h-3.5 w-3.5 text-[#34C759]" />
            <span>{item}</span>
          </span>
        ))}
      </div>
    </section>
  )
}
