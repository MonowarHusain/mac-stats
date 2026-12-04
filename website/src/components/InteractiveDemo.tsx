import { useEffect, useState } from 'react'
import { ChevronRight, Zap } from 'lucide-react'

type PowerMode = 'charging' | 'hold' | 'discharging'
type PanelKey = 'battery' | 'ram' | 'network' | 'gpu'

const SPARK_BARS = '▁▂▃▄▅▆▇█'

function toSparkline(values: number[], lo: number, hi: number): string {
  const span = hi - lo
  return values
    .map((v) => {
      const ratio = span > 0 ? Math.max(0, Math.min(1, (v - lo) / span)) : 0
      const idx = Math.min(SPARK_BARS.length - 1, Math.round(ratio * (SPARK_BARS.length - 1)))
      return SPARK_BARS[idx]
    })
    .join('')
}

export function InteractiveDemo() {
  const [dropdownOpen, setDropdownOpen] = useState(true)
  const [activePanel, setActivePanel] = useState<PanelKey>('battery')
  const [powerMode, setPowerMode] = useState<PowerMode>('charging')
  const [spikeTicks, setSpikeTicks] = useState(0)
  const [cpuPct, setCpuPct] = useState(14)
  const [gpuPct, setGpuPct] = useState(14)
  const [ramPct, setRamPct] = useState(70)
  const [netKbs, setNetKbs] = useState(428)
  const [pillModules, setPillModules] = useState({
    cpu: true,
    ram: true,
    battery: true,
    gpu: false,
  })

  const [history, setHistory] = useState({
    cpu: [11, 13, 12, 15, 14, 16, 13, 14],
    gpu: [9, 11, 10, 14, 13, 15, 12, 14],
    ram: [68, 69, 69, 70, 70, 71, 70, 70],
    net: [210, 320, 290, 410, 380, 460, 390, 428],
    batt: [77, 78, 78, 79, 79, 79, 80, 80],
  })

  useEffect(() => {
    const id = window.setInterval(() => {
      setSpikeTicks((prev) => {
        const nextSpike = prev > 0 ? prev - 1 : 0
        const nextCpu =
          prev > 0
            ? Math.round(82 + Math.random() * 14)
            : Math.max(8, Math.min(28, Math.round(14 + (Math.random() - 0.5) * 8)))
        const nextGpu =
          prev > 0
            ? Math.round(74 + Math.random() * 18)
            : Math.max(6, Math.min(24, Math.round(14 + (Math.random() - 0.5) * 6)))
        const nextRam = prev > 0 ? 86 : 70
        const nextNet =
          prev > 0
            ? Math.round(2200 + Math.random() * 1400)
            : Math.max(120, Math.min(820, Math.round(420 + (Math.random() - 0.5) * 180)))

        setCpuPct(nextCpu)
        setGpuPct(nextGpu)
        setRamPct(nextRam)
        setNetKbs(nextNet)
        setHistory((h) => ({
          cpu: [...h.cpu.slice(-7), nextCpu],
          gpu: [...h.gpu.slice(-7), nextGpu],
          ram: [...h.ram.slice(-7), nextRam],
          net: [...h.net.slice(-7), nextNet],
          batt: h.batt,
        }))
        return nextSpike
      })
    }, 1800)
    return () => window.clearInterval(id)
  }, [])

  const watts = powerMode === 'charging' ? 24.5 : powerMode === 'hold' ? 0.0 : -8.2
  const flowBadge = Math.abs(watts) < 0.05 ? '0.0W' : `${watts > 0 ? '+' : ''}${watts.toFixed(1)}W`
  const flowLong = Math.abs(watts) < 0.05 ? '0.00W' : `${watts > 0 ? '+' : ''}${watts.toFixed(2)}W`

  const pillParts: string[] = []
  if (pillModules.cpu) pillParts.push(`${cpuPct}%`)
  if (pillModules.ram) pillParts.push(`${ramPct}%`)
  if (pillModules.battery) pillParts.push(`80% (${flowBadge})`)
  if (pillModules.gpu) pillParts.push(`G${gpuPct}%`)

  const ramUsedGb = (16 * (ramPct / 100)).toFixed(2)
  const ramFreeGb = (16 - Number(ramUsedGb)).toFixed(2)
  const wiredGb = '2.56'
  const compGb = '4.12'
  const appGb = Math.max(1.2, Number(ramUsedGb) - Number(wiredGb) - Number(compGb)).toFixed(2)

  const menubarIconSrc = `${import.meta.env.BASE_URL}menubar-icon.png`

  const triggerSpike = () => {
    setSpikeTicks(4)
    setCpuPct(91)
    setGpuPct(82)
    setRamPct(86)
    setNetKbs(2840)
  }

  return (
    <section id="demo" className="mx-auto max-w-6xl px-5 pb-16">
      <div className="mb-8 text-center">
        <h2 className="text-2xl font-bold tracking-tight text-[#1D1D1F] sm:text-3xl dark:text-[#F5F5F7]">
          Interactive Menu Bar &amp; Cascading Detail Panels
        </h2>
        <p className="mx-auto mt-2 max-w-2xl text-sm text-[#6E6E73] dark:text-[#A1A1A6]">
          Click the menu bar pill to toggle the live dropdown, switch battery power states, or hover any sensor row
          to inspect its side panel.
        </p>
      </div>

      <div className="overflow-hidden rounded-2xl border border-black/[0.08] bg-white shadow-sm dark:border-white/[0.10] dark:bg-[#141417]">
        {/* Simulator Toolbar + Menu Bar */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-black/[0.08] bg-[#FBFBFD]/90 px-4 py-2.5 backdrop-blur-md dark:border-white/[0.10] dark:bg-[#1C1C20]/90">
          <div className="flex items-center gap-2">
            <span className="h-3 w-3 rounded-full bg-[#FF5F56]" />
            <span className="h-3 w-3 rounded-full bg-[#FFBD2E]" />
            <span className="h-3 w-3 rounded-full bg-[#27C93F]" />
            <span className="ml-2 hidden text-xs font-medium text-[#6E6E73] sm:inline dark:text-[#A1A1A6]">
              macOS Menu Bar Preview
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-full border border-black/[0.08] bg-[#F2F2F5] p-0.5 text-xs dark:border-white/[0.10] dark:bg-[#0B0B0D]">
              {(
                [
                  ['charging', 'Charging +24.5W'],
                  ['hold', 'On Hold 0.0W'],
                  ['discharging', 'Discharging -8.2W'],
                ] as const
              ).map(([mode, label]) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => {
                    setPowerMode(mode)
                    setActivePanel('battery')
                  }}
                  className={`rounded-full px-2.5 py-1 text-[11px] font-medium transition ${
                    powerMode === mode
                      ? 'bg-white text-[#1D1D1F] shadow-xs dark:bg-[#2C2C30] dark:text-[#F5F5F7]'
                      : 'text-[#6E6E73] hover:text-[#1D1D1F] dark:text-[#A1A1A6] dark:hover:text-[#F5F5F7]'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={triggerSpike}
              className="inline-flex items-center gap-1 rounded-full border border-[#FF9500]/40 bg-[#FF9500]/10 px-3 py-1 text-[11px] font-semibold text-[#C96B00] transition hover:bg-[#FF9500]/20 dark:text-[#FF9500]"
            >
              <Zap className="h-3 w-3" />
              <span>{spikeTicks > 0 ? 'Load Spike Active' : 'Simulate Load Spike'}</span>
            </button>

            <button
              type="button"
              onClick={() => setDropdownOpen((o) => !o)}
              className="font-mono-tabular inline-flex items-center gap-1.5 rounded-md border border-black/[0.12] bg-white px-2.5 py-1 text-xs font-semibold text-[#1D1D1F] shadow-xs transition hover:border-[#007AFF] dark:border-white/[0.15] dark:bg-[#0B0B0D] dark:text-[#F5F5F7]"
            >
              <img src={menubarIconSrc} alt="" className="h-3.5 w-3.5 dark:invert" />
              <span>{pillParts.length > 0 ? pillParts.join(' · ') : 'mac-stats'}</span>
            </button>
          </div>
        </div>

        {/* Interactive Dropdown + Cascading Panel Stage */}
        <div className="bg-[#F5F5F7] p-5 sm:p-7 dark:bg-[#0B0B0D]">
          {!dropdownOpen ? (
            <div className="rounded-xl border border-dashed border-black/[0.12] py-12 text-center text-sm text-[#6E6E73] dark:border-white/[0.12] dark:text-[#A1A1A6]">
              Dropdown closed — click the menu bar pill in the top-right to open live telemetry.
            </div>
          ) : (
            <div className="mx-auto grid max-w-4xl grid-cols-1 items-start gap-4 md:grid-cols-2">
              {/* Left: Main NSMenu Dropdown */}
              <div className="font-mono-tabular rounded-xl border border-black/[0.09] bg-white p-2 text-xs shadow-sm dark:border-white/[0.12] dark:bg-[#141417]">
                <div className="flex items-center justify-between px-2.5 py-1.5 text-[#6E6E73] dark:text-[#A1A1A6]">
                  <span>CPU · Load {(1.25 + cpuPct / 30).toFixed(2)}</span>
                  <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">{cpuPct}%</span>
                </div>

                {(
                  [
                    {
                      key: 'battery' as PanelKey,
                      label: `Battery: 80% (${flowBadge})`,
                      status:
                        powerMode === 'charging'
                          ? 'Charging'
                          : powerMode === 'hold'
                            ? 'On Hold'
                            : 'Battery',
                    },
                    {
                      key: 'ram' as PanelKey,
                      label: `RAM: ${ramUsedGb} / 16.0 GB`,
                      status: `${ramPct}%`,
                    },
                    {
                      key: 'network' as PanelKey,
                      label: `Net en0: ↓ ${netKbs >= 1024 ? (netKbs / 1024).toFixed(1) + ' MB/s' : netKbs + ' KB/s'}`,
                      status: 'UP',
                    },
                    {
                      key: 'gpu' as PanelKey,
                      label: `GPU: Apple Silicon`,
                      status: `${gpuPct}%`,
                    },
                  ] as const
                ).map((row) => {
                  const selected = activePanel === row.key
                  return (
                    <button
                      key={row.key}
                      type="button"
                      onMouseEnter={() => setActivePanel(row.key)}
                      onClick={() => setActivePanel(row.key)}
                      className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left transition ${
                        selected
                          ? 'bg-[#007AFF] text-white'
                          : 'text-[#1D1D1F] hover:bg-black/[0.04] dark:text-[#F5F5F7] dark:hover:bg-white/[0.06]'
                      }`}
                    >
                      <span>{row.label}</span>
                      <span className="inline-flex items-center gap-1">
                        <span className={selected ? 'text-white/90' : 'text-[#6E6E73] dark:text-[#A1A1A6]'}>
                          {row.status}
                        </span>
                        <ChevronRight className="h-3.5 w-3.5" />
                      </span>
                    </button>
                  )
                })}

                <div className="my-1.5 h-px bg-black/[0.08] dark:bg-white/[0.10]" />

                <div className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1">
                  <span className="text-[11px] text-[#6E6E73] dark:text-[#A1A1A6]">Pill Toggles</span>
                  <div className="flex gap-1">
                    {(['cpu', 'ram', 'battery', 'gpu'] as const).map((k) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setPillModules((p) => ({ ...p, [k]: !p[k] }))}
                        className={`rounded px-2 py-0.5 text-[10px] font-semibold uppercase transition ${
                          pillModules[k]
                            ? 'bg-[#007AFF]/15 text-[#007AFF]'
                            : 'bg-black/[0.05] text-[#6E6E73] dark:bg-white/[0.06] dark:text-[#A1A1A6]'
                        }`}
                      >
                        {k}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="my-1.5 h-px bg-black/[0.08] dark:bg-white/[0.10]" />
                <div className="flex justify-between px-2.5 py-1 text-[11px] text-[#6E6E73] dark:text-[#A1A1A6]">
                  <span>Bluetooth · AirPods Pro</span>
                  <span>L:92% R:90%</span>
                </div>
                <div className="flex justify-between px-2.5 py-1 text-[11px] text-[#6E6E73] dark:text-[#A1A1A6]">
                  <span>Open Dashboard</span>
                  <span>127.0.0.1:4598</span>
                </div>
              </div>

              {/* Right: Cascading Side Detail Panel */}
              <div className="font-mono-tabular rounded-xl border border-black/[0.09] bg-white p-3 text-xs shadow-sm dark:border-white/[0.12] dark:bg-[#141417]">
                {activePanel === 'battery' && (
                  <>
                    <div className="mb-2 flex items-center justify-between border-b border-black/[0.08] pb-2 dark:border-white/[0.10]">
                      <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">Battery Detail</span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                          powerMode === 'charging'
                            ? 'bg-[#34C759]/15 text-[#248A3D] dark:text-[#34C759]'
                            : powerMode === 'hold'
                              ? 'bg-[#FF9500]/15 text-[#B25E00] dark:text-[#FF9500]'
                              : 'bg-[#FF3B30]/15 text-[#C9261E] dark:text-[#FF3B30]'
                        }`}
                      >
                        {powerMode === 'charging' ? 'CHARGING' : powerMode === 'hold' ? '80% HOLD' : 'DISCHARGING'}
                      </span>
                    </div>
                    <div className="mb-2.5 rounded-lg bg-[#F5F5F7] px-2.5 py-1.5 text-[#007AFF] dark:bg-[#0B0B0D]">
                      {toSparkline(history.batt, 0, 100)}  Flow: {flowBadge}
                    </div>
                    <div className="space-y-1.5 text-[#6E6E73] dark:text-[#A1A1A6]">
                      <div className="flex justify-between">
                        <span>Power Flow</span>
                        <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {flowLong} · {powerMode === 'charging' ? '+2010' : powerMode === 'hold' ? '0' : '-715'}mA · 12.18V
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span>Capacity / Health</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">4618 / 4790 mAh (96%)</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Cycles / Temp</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">64c · 31.2°C / 88°F</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Adapter Specs</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {powerMode === 'discharging' ? 'Unplugged' : '67.0 / 70W · 20.0V · 3350mA'}
                        </span>
                      </div>
                    </div>
                  </>
                )}

                {activePanel === 'ram' && (
                  <>
                    <div className="mb-2 flex items-center justify-between border-b border-black/[0.08] pb-2 dark:border-white/[0.10]">
                      <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
                        RAM Detail (vm_stat)
                      </span>
                      <span className="rounded-full bg-[#34C759]/15 px-2 py-0.5 text-[10px] font-semibold text-[#248A3D] dark:text-[#34C759]">
                        PRESSURE: 29%
                      </span>
                    </div>
                    <div className="mb-2.5 rounded-lg bg-[#F5F5F7] px-2.5 py-1.5 text-[#007AFF] dark:bg-[#0B0B0D]">
                      {toSparkline(history.ram, 0, 100)}  Used: {ramPct}%
                    </div>
                    <div className="space-y-1.5 text-[#6E6E73] dark:text-[#A1A1A6]">
                      <div className="flex justify-between">
                        <span>Used / Free</span>
                        <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {ramUsedGb}G / {ramFreeGb}G free
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span>App / Wired / Comp</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {appGb}G · {wiredGb}G · {compGb}G
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span>Top Process #1</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">WindowServer · 412M</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Top Process #2</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">Safari · 368M</span>
                      </div>
                    </div>
                  </>
                )}

                {activePanel === 'network' && (
                  <>
                    <div className="mb-2 flex items-center justify-between border-b border-black/[0.08] pb-2 dark:border-white/[0.10]">
                      <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">Network (en0)</span>
                      <span className="rounded-full bg-[#34C759]/15 px-2 py-0.5 text-[10px] font-semibold text-[#248A3D] dark:text-[#34C759]">
                        ACTIVE NIC
                      </span>
                    </div>
                    <div className="mb-2.5 rounded-lg bg-[#F5F5F7] px-2.5 py-1.5 text-[#007AFF] dark:bg-[#0B0B0D]">
                      {toSparkline(history.net, 0, 3500)}  ↓ {netKbs} KB/s
                    </div>
                    <div className="space-y-1.5 text-[#6E6E73] dark:text-[#A1A1A6]">
                      <div className="flex justify-between">
                        <span>Interface / LAN IP</span>
                        <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">en0 · 192.168.1.24</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Session RX / TX (en0)</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">1.84 GB / 0.21 GB</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Active Sockets</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">34 TCP / 11 UDP</span>
                      </div>
                      <div className="flex justify-between">
                        <span>VPN Tunnel (utun)</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">Disconnected</span>
                      </div>
                    </div>
                  </>
                )}

                {activePanel === 'gpu' && (
                  <>
                    <div className="mb-2 flex items-center justify-between border-b border-black/[0.08] pb-2 dark:border-white/[0.10]">
                      <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">Apple Silicon GPU</span>
                      <span className="rounded-full bg-[#007AFF]/15 px-2 py-0.5 text-[10px] font-semibold text-[#007AFF]">
                        IOACCELERATOR
                      </span>
                    </div>
                    <div className="mb-2.5 rounded-lg bg-[#F5F5F7] px-2.5 py-1.5 text-[#007AFF] dark:bg-[#0B0B0D]">
                      {toSparkline(history.gpu, 0, 100)}  Util: {gpuPct}%
                    </div>
                    <div className="space-y-1.5 text-[#6E6E73] dark:text-[#A1A1A6]">
                      <div className="flex justify-between">
                        <span>Device Utilisation</span>
                        <span className="font-semibold text-[#1D1D1F] dark:text-[#F5F5F7]">{gpuPct}%</span>
                      </div>
                      <div className="flex justify-between">
                        <span>Renderer / Tiler</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {Math.round(gpuPct * 0.85)}% | {Math.round(gpuPct * 0.45)}%
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span>Allocated / In Use</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {Math.round(320 + gpuPct * 6)} / 512 MB
                        </span>
                      </div>
                      <div className="flex justify-between">
                        <span>Thermal Pressure</span>
                        <span className="text-[#1D1D1F] dark:text-[#F5F5F7]">
                          {cpuPct >= 85 ? 'Serious' : 'Nominal'}
                        </span>
                      </div>
                    </div>
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </section>
  )
}
