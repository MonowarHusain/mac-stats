import { useEffect, useState } from 'react'
import { Navbar } from './components/Navbar'
import { Hero } from './components/Hero'
import { InteractiveDemo } from './components/InteractiveDemo'
import { FeatureGrid } from './components/FeatureGrid'
import { SetupGuide } from './components/SetupGuide'
import { PrivacyOrArchitecture } from './components/PrivacyOrArchitecture'
import { FaqSection } from './components/FaqSection'
import { Footer } from './components/Footer'

function readInitialTheme(): 'light' | 'dark' {
  if (typeof document !== 'undefined') {
    const attr = document.documentElement.getAttribute('data-theme')
    if (attr === 'dark' || attr === 'light') return attr
  }
  return 'light'
}

export function App() {
  const [theme, setTheme] = useState<'light' | 'dark'>(readInitialTheme)

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme)
    document.documentElement.classList.toggle('dark', theme === 'dark')
    try {
      localStorage.setItem('mac-stats-theme', theme)
    } catch {
      // ignore storage errors
    }
  }, [theme])

  return (
    <div className="min-h-screen bg-[#FBFBFD] text-[#1D1D1F] dark:bg-[#0B0B0D] dark:text-[#F5F5F7]">
      <Navbar
        theme={theme}
        onToggleTheme={() => setTheme((prev) => (prev === 'dark' ? 'light' : 'dark'))}
      />
      <main>
        <Hero />
        <InteractiveDemo />
        <FeatureGrid />
        <SetupGuide />
        <PrivacyOrArchitecture />
        <FaqSection />
      </main>
      <Footer />
    </div>
  )
}

export default App
