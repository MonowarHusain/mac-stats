import { useEffect, useState } from 'react'

export interface ReleaseInfo {
  tag: string
  dmgUrl: string
  shaUrl: string
}

const FALLBACK_RELEASE: ReleaseInfo = {
  tag: 'v1.1.0',
  dmgUrl: 'https://github.com/MonowarHusain/mac-stats/releases/latest/download/MacStats-arm64.dmg',
  shaUrl: 'https://github.com/MonowarHusain/mac-stats/releases/latest/download/MacStats-arm64.dmg.sha256',
}

export function useLatestRelease(): ReleaseInfo {
  const [release, setRelease] = useState<ReleaseInfo>(FALLBACK_RELEASE)

  useEffect(() => {
    const controller = new AbortController()
    fetch('https://api.github.com/repos/MonowarHusain/mac-stats/releases/latest', {
      signal: controller.signal,
      headers: { Accept: 'application/vnd.github+json' },
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data || typeof data.tag_name !== 'string') return
        const assets: Array<{ name?: string; browser_download_url?: string }> = Array.isArray(data.assets)
          ? data.assets
          : []
        const dmgAsset = assets.find((a) => typeof a.name === 'string' && a.name.endsWith('.dmg'))
        const shaAsset = assets.find((a) => typeof a.name === 'string' && a.name.endsWith('.sha256'))
        setRelease({
          tag: data.tag_name,
          dmgUrl: dmgAsset?.browser_download_url || FALLBACK_RELEASE.dmgUrl,
          shaUrl: shaAsset?.browser_download_url || FALLBACK_RELEASE.shaUrl,
        })
      })
      .catch(() => {})

    return () => controller.abort()
  }, [])

  return release
}
