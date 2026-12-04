export function Footer() {
  return (
    <footer className="border-t border-black/[0.08] bg-[#FBFBFD] dark:border-white/[0.10] dark:bg-[#0B0B0D]">
      <div className="mx-auto flex max-w-6xl flex-col items-center justify-between gap-4 px-5 py-8 text-xs text-[#6E6E73] sm:flex-row dark:text-[#A1A1A6]">
        <div>
          mac-stats &bull; MIT License &bull; Built by Monowar Husain &middot;{' '}
          <a
            href="https://imono.pro.bd"
            target="_blank"
            rel="noopener noreferrer"
            className="font-medium text-[#1D1D1F] hover:underline dark:text-[#F5F5F7]"
          >
            iMono
          </a>
        </div>
        <div className="flex flex-wrap items-center gap-5">
          <a
            href="https://imono.pro.bd"
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-[#1D1D1F] dark:hover:text-[#F5F5F7]"
          >
            iMono
          </a>
          <a
            href="https://github.com/MonowarHusain/mac-stats"
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-[#1D1D1F] dark:hover:text-[#F5F5F7]"
          >
            GitHub
          </a>
          <a
            href="https://github.com/MonowarHusain/mac-stats/blob/main/CHANGELOG.md"
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-[#1D1D1F] dark:hover:text-[#F5F5F7]"
          >
            Changelog
          </a>
          <a
            href="https://github.com/MonowarHusain/mac-stats/blob/main/SECURITY.md"
            target="_blank"
            rel="noopener noreferrer"
            className="hover:text-[#1D1D1F] dark:hover:text-[#F5F5F7]"
          >
            Security
          </a>
        </div>
      </div>
    </footer>
  )
}
