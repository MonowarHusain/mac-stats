import { ChevronDown } from 'lucide-react'

const FAQS = [
  {
    q: 'Why does macOS show a Gatekeeper warning on first launch?',
    a: 'mac-stats is ad-hoc signed rather than paid-Apple-notarized, so macOS tags browser downloads with com.apple.quarantine. Run xattr -cr /Applications/MacStats.app once in Terminal or click Open Anyway in System Settings -> Privacy & Security.',
  },
  {
    q: 'How is mac-stats ~49 MB when Activity Monitor shows other apps at 185 MB?',
    a: 'We package using PyInstaller --onedir (single process without temporary /tmp extraction), strip heavy stdlib modules like tkinter/unittest, avoid embedded WKWebView browsers for cascading panels, and drain Cocoa autorelease pools on every 1.5s tick.',
  },
  {
    q: 'Does it drain battery in the background or prevent sleep?',
    a: 'No. Collectors use split cadences (fast 2s, medium 5s, slow 60s), sleep/wake intervals over 10s are discarded by the spike guard, and mac-stats never takes PM assertions or holds wake locks.',
  },
  {
    q: "Why doesn't it show my Public IP or Wi-Fi SSID?",
    a: 'Reading Wi-Fi SSID on modern macOS triggers Location Services prompts, and fetching public IPs requires outbound network requests. Keeping both out guarantees zero permissions and 100% offline operation.',
  },
  {
    q: 'How do I read live metrics from scripts, tmux, or Raycast?',
    a: 'Query http://127.0.0.1:4598/api/stats locally using curl, python3, or jq. Every collector field (cpu, gpu, memory, battery, network, bluetooth, clocks, ports) is exposed with millisecond timestamps.',
  },
]

export function FaqSection() {
  return (
    <section id="faq" className="mx-auto max-w-4xl px-5 py-14">
      <div className="mb-8 text-center">
        <h2 className="text-2xl font-bold tracking-tight text-[#1D1D1F] sm:text-3xl dark:text-[#F5F5F7]">
          Frequently Asked Questions
        </h2>
      </div>

      <div className="space-y-3">
        {FAQS.map((item) => (
          <details
            key={item.q}
            className="group rounded-2xl border border-black/[0.08] bg-white px-5 py-4 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]"
          >
            <summary className="flex cursor-pointer list-none items-center justify-between gap-4 text-sm font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
              <span>{item.q}</span>
              <ChevronDown className="h-4 w-4 shrink-0 text-[#6E6E73] transition group-open:rotate-180 dark:text-[#A1A1A6]" />
            </summary>
            <p className="mt-3 text-sm leading-relaxed text-[#6E6E73] dark:text-[#A1A1A6]">{item.a}</p>
          </details>
        ))}
      </div>
    </section>
  )
}
