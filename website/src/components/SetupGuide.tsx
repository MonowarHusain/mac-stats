import { useState } from 'react'
import { Check, Copy, Download, FolderInput, ShieldAlert, Terminal } from 'lucide-react'
import { useLatestRelease } from '../release'

type InstallTab = 'dmg' | 'source' | 'curl'

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)

  const handleCopy = () => {
    const finish = () => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1400)
    }
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).then(finish).catch(() => {})
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
      finish()
    }
  }

  return (
    <button
      type="button"
      onClick={handleCopy}
      className="inline-flex shrink-0 items-center gap-1 rounded-md border border-black/[0.08] bg-white px-2.5 py-1 text-[11px] font-medium text-[#1D1D1F] transition hover:border-black/25 dark:border-white/[0.12] dark:bg-[#1C1C20] dark:text-[#F5F5F7]"
    >
      {copied ? (
        <>
          <Check className="h-3 w-3 text-[#34C759]" />
          <span>Copied</span>
        </>
      ) : (
        <>
          <Copy className="h-3 w-3" />
          <span>Copy</span>
        </>
      )}
    </button>
  )
}

const SOURCE_CMD = `git clone https://github.com/MonowarHusain/mac-stats.git
cd mac-stats
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python monitor.py

# Optional: auto-start at login
.venv/bin/python monitor.py --install-agent`

const CURL_CMD = `# Pretty-print full local telemetry snapshot
curl -s http://127.0.0.1:4598/api/stats | jq

# Trigger immediate slow/medium sensor scan & check CLI version
curl -s -X POST http://127.0.0.1:4598/api/refresh
.venv/bin/python monitor.py --version`

export function SetupGuide() {
  const [tab, setTab] = useState<InstallTab>('dmg')
  const release = useLatestRelease()

  const shaCmd = 'shasum -a 256 -c MacStats-arm64.dmg.sha256'
  const xattrCmd = 'xattr -cr /Applications/MacStats.app'

  return (
    <section id="install" className="mx-auto max-w-6xl px-5 py-14">
      <div className="mb-8 flex flex-col items-center justify-between gap-4 sm:flex-row">
        <div>
          <h2 className="text-2xl font-bold tracking-tight text-[#1D1D1F] sm:text-3xl dark:text-[#F5F5F7]">
            Install in 30 Seconds
          </h2>
          <p className="mt-1 text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
            Native Apple Silicon DMG bundle, Python source setup, or direct localhost JSON API.
          </p>
        </div>

        <div className="inline-flex rounded-full border border-black/[0.08] bg-[#F2F2F5] p-1 text-xs dark:border-white/[0.10] dark:bg-[#141417]">
          {(
            [
              ['dmg', 'DMG App (Recommended)'],
              ['source', 'Install from Source'],
              ['curl', 'curl /api/stats'],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setTab(key)}
              className={`rounded-full px-3.5 py-1.5 font-medium transition ${
                tab === key
                  ? 'bg-white text-[#1D1D1F] shadow-xs dark:bg-[#2C2C30] dark:text-[#F5F5F7]'
                  : 'text-[#6E6E73] hover:text-[#1D1D1F] dark:text-[#A1A1A6] dark:hover:text-[#F5F5F7]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'dmg' && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          {/* Step 1 */}
          <div className="flex flex-col justify-between rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
            <div>
              <div className="mb-3 flex items-center justify-between">
                <span className="font-mono-tabular text-xs font-semibold text-[#007AFF]">STEP 1</span>
                <Download className="h-4 w-4 text-[#6E6E73] dark:text-[#A1A1A6]" />
              </div>
              <h3 className="text-base font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">Download &amp; Verify</h3>
              <p className="mt-2 text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
                Download <code className="font-mono-tabular text-xs">MacStats-arm64.dmg</code> ({release.tag}) and
                optionally check its SHA-256 digest.
              </p>
              <div className="mt-4 flex flex-wrap items-center gap-2">
                <a
                  href={release.dmgUrl}
                  className="inline-flex items-center gap-1.5 rounded-full bg-[#007AFF] px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-[#0066D6]"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span>Download .dmg</span>
                </a>
                <a
                  href={release.shaUrl}
                  className="text-xs font-medium text-[#007AFF] hover:underline"
                >
                  .sha256
                </a>
              </div>
            </div>

            <div className="mt-4 flex items-center justify-between gap-2 rounded-xl border border-black/[0.08] bg-[#FBFBFD] px-3 py-2 dark:border-white/[0.10] dark:bg-[#0B0B0D]">
              <code className="font-mono-tabular overflow-x-auto whitespace-nowrap text-[11px] text-[#1D1D1F] dark:text-[#F5F5F7]">
                {shaCmd}
              </code>
              <CopyButton text={shaCmd} />
            </div>
          </div>

          {/* Step 2 */}
          <div className="flex flex-col justify-between rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
            <div>
              <div className="mb-3 flex items-center justify-between">
                <span className="font-mono-tabular text-xs font-semibold text-[#007AFF]">STEP 2</span>
                <FolderInput className="h-4 w-4 text-[#6E6E73] dark:text-[#A1A1A6]" />
              </div>
              <h3 className="text-base font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">Drag to Applications</h3>
              <p className="mt-2 text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
                Mount <code className="font-mono-tabular text-xs">MacStats-arm64.dmg</code> and drag{' '}
                <strong>MacStats.app</strong> into <strong>/Applications</strong>.
              </p>
            </div>
            <div className="mt-4 rounded-xl border border-black/[0.08] bg-[#FBFBFD] p-3 text-xs text-[#6E6E73] dark:border-white/[0.10] dark:bg-[#0B0B0D] dark:text-[#A1A1A6]">
              Packaged as a lean <code className="font-mono-tabular">--onedir</code> bundle with{' '}
              <code className="font-mono-tabular">LSUIElement = true</code> (menu bar only, zero Dock icon).
            </div>
          </div>

          {/* Step 3 */}
          <div className="flex flex-col justify-between rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
            <div>
              <div className="mb-3 flex items-center justify-between">
                <span className="font-mono-tabular text-xs font-semibold text-[#007AFF]">STEP 3</span>
                <ShieldAlert className="h-4 w-4 text-[#6E6E73] dark:text-[#A1A1A6]" />
              </div>
              <h3 className="text-base font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
                Clear Gatekeeper &amp; Launch
              </h3>
              <p className="mt-2 text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
                Run the command below once (or open <em>System Settings → Privacy &amp; Security → Open Anyway</em>),
                then enable <strong>Launch at Login</strong> in the dropdown.
              </p>
            </div>

            <div className="mt-4 flex items-center justify-between gap-2 rounded-xl border border-black/[0.08] bg-[#FBFBFD] px-3 py-2 dark:border-white/[0.10] dark:bg-[#0B0B0D]">
              <code className="font-mono-tabular overflow-x-auto whitespace-nowrap text-[11px] text-[#1D1D1F] dark:text-[#F5F5F7]">
                {xattrCmd}
              </code>
              <CopyButton text={xattrCmd} />
            </div>
          </div>
        </div>
      )}

      {tab === 'source' && (
        <div className="rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
          <div className="mb-3 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
              <Terminal className="h-4 w-4 text-[#007AFF]" />
              <span>Run from Source (Python 3.9+)</span>
            </div>
            <CopyButton text={SOURCE_CMD} />
          </div>
          <pre className="font-mono-tabular overflow-x-auto rounded-xl border border-black/[0.08] bg-[#FBFBFD] p-4 text-xs leading-relaxed text-[#1D1D1F] dark:border-white/[0.10] dark:bg-[#0B0B0D] dark:text-[#F5F5F7]">
            {SOURCE_CMD}
          </pre>
        </div>
      )}

      {tab === 'curl' && (
        <div className="rounded-2xl border border-black/[0.08] bg-white p-6 shadow-xs dark:border-white/[0.10] dark:bg-[#141417]">
          <div className="mb-3 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
              <Terminal className="h-4 w-4 text-[#007AFF]" />
              <span>Local JSON API (127.0.0.1:4598)</span>
            </div>
            <CopyButton text={CURL_CMD} />
          </div>
          <pre className="font-mono-tabular overflow-x-auto rounded-xl border border-black/[0.08] bg-[#FBFBFD] p-4 text-xs leading-relaxed text-[#1D1D1F] dark:border-white/[0.10] dark:bg-[#0B0B0D] dark:text-[#F5F5F7]">
            {CURL_CMD}
          </pre>
        </div>
      )}
    </section>
  )
}
