import { Download, Github, Moon, Sun } from 'lucide-react'
import { useLatestRelease } from '../release'

interface NavbarProps {
  theme: 'light' | 'dark'
  onToggleTheme: () => void
}

const NAV_LINKS = [
  { label: 'Demo', href: '#demo' },
  { label: 'Features', href: '#features' },
  { label: 'Install', href: '#install' },
  { label: 'Privacy', href: '#privacy' },
  { label: 'FAQ', href: '#faq' },
]

export function Navbar({ theme, onToggleTheme }: NavbarProps) {
  const release = useLatestRelease()
  const iconSrc = `${import.meta.env.BASE_URL}app-icon.png`

  return (
    <header className="sticky top-0 z-50 border-b border-black/[0.08] bg-[#FBFBFD]/80 backdrop-blur-xl dark:border-white/[0.10] dark:bg-[#0B0B0D]/80">
      <nav className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-5 py-2.5">
        <div className="flex items-center gap-2.5 text-[#1D1D1F] dark:text-[#F5F5F7]">
          <a href="#top" className="flex items-center gap-2.5">
            <img src={iconSrc} alt="mac-stats icon" className="h-7 w-7 rounded-lg" />
            <span className="text-sm font-semibold tracking-tight">mac-stats</span>
          </a>
          <a
            href="https://imono.pro.bd"
            target="_blank"
            rel="noopener noreferrer"
            className="rounded-md border border-black/[0.08] bg-white px-2 py-0.5 text-[11px] font-medium text-[#6E6E73] transition hover:text-[#1D1D1F] dark:border-white/[0.10] dark:bg-[#141417] dark:text-[#A1A1A6] dark:hover:text-[#F5F5F7]"
          >
            by iMono
          </a>
        </div>

        <div className="hidden items-center gap-6 text-[13px] font-medium text-[#6E6E73] dark:text-[#A1A1A6] md:flex">
          {NAV_LINKS.map((item) => (
            <a
              key={item.href}
              href={item.href}
              className="transition hover:text-[#1D1D1F] dark:hover:text-[#F5F5F7]"
            >
              {item.label}
            </a>
          ))}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onToggleTheme}
            aria-label="Toggle Light and Dark mode"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-black/[0.08] bg-white text-[#1D1D1F] transition hover:border-black/20 dark:border-white/[0.10] dark:bg-[#141417] dark:text-[#F5F5F7] dark:hover:border-white/25"
          >
            {theme === 'dark' ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>

          <a
            href="https://github.com/MonowarHusain/mac-stats"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="GitHub Repository"
            className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-black/[0.08] bg-white text-[#1D1D1F] transition hover:border-black/20 dark:border-white/[0.10] dark:bg-[#141417] dark:text-[#F5F5F7] dark:hover:border-white/25"
          >
            <Github className="h-4 w-4" />
          </a>

          <a
            href={release.dmgUrl}
            className="inline-flex items-center gap-1.5 rounded-full bg-[#007AFF] px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-[#0066D6]"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Download (.dmg)</span>
          </a>
        </div>
      </nav>
    </header>
  )
}
