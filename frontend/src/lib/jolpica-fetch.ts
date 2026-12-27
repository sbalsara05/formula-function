// Jolpica rate-limits burst traffic with HTTP 403/429 and an empty body.
// Generic driver/team pages fan out many requests, so a single retrying fetch
// keeps those failures from being rendered as zeros, empty careers, or 404s.

const JOLPICA_UA = 'formula-function/1.0 (+https://github.com/sbalsara05/formula-function)'
const RETRY_STATUSES = new Set([403, 429, 500, 502, 503, 504])
const RETRY_DELAYS_MS = [0, 500, 1500, 3000, 5000]

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

export async function fetchJolpica(
  url: string,
  revalidate: number,
  fetchImpl: typeof fetch = fetch,
): Promise<Response | null> {
  let last: Response | null = null

  for (let attempt = 0; attempt < RETRY_DELAYS_MS.length; attempt++) {
    if (RETRY_DELAYS_MS[attempt]) await sleep(RETRY_DELAYS_MS[attempt])
    try {
      const res = await fetchImpl(url, {
        headers: { 'User-Agent': JOLPICA_UA, Accept: 'application/json' },
        // The first attempt may use the Next.js data cache. Retries must bypass
        // it so a cached 403/429 is not reused for the rest of the window.
        ...(attempt === 0
          ? { next: { revalidate } }
          : { cache: 'no-store' as const }),
      })
      last = res
      if (res.ok) return res
      if (!RETRY_STATUSES.has(res.status)) return res
    } catch {
      last = null
    }
  }

  return last
}

export async function jolpicaJson<T>(
  url: string,
  revalidate: number,
  fetchImpl: typeof fetch = fetch,
): Promise<T | null> {
  const res = await fetchJolpica(url, revalidate, fetchImpl)
  if (!res?.ok) return null
  try {
    return (await res.json()) as T
  } catch {
    return null
  }
}
