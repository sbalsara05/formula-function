/** Jolpica `current` rolls to the next championship year on 1 January, before any race.
 *  Standings lists and entry lists are then empty until round 1. Callers should fall
 *  back to the previous season so the latest completed championship stays visible. */

export function previousJolpicaSeason(season: unknown): string | null {
  const year = typeof season === 'number' ? season : Number.parseInt(String(season ?? ''), 10)
  if (!Number.isFinite(year) || year <= 1950) return null
  return String(year - 1)
}

export function jolpicaStandingsSeason(data: unknown): string | null {
  const season = (data as { MRData?: { StandingsTable?: { season?: unknown } } })
    ?.MRData?.StandingsTable?.season
  return season != null && String(season) ? String(season) : null
}

export function jolpicaDriverTableSeason(data: unknown): string | null {
  const season = (data as { MRData?: { DriverTable?: { season?: unknown } } })
    ?.MRData?.DriverTable?.season
  return season != null && String(season) ? String(season) : null
}

export function jolpicaStandingsList(data: unknown): Record<string, unknown> | null {
  const list = (data as { MRData?: { StandingsTable?: { StandingsLists?: unknown[] } } })
    ?.MRData?.StandingsTable?.StandingsLists?.[0]
  return list && typeof list === 'object' ? list as Record<string, unknown> : null
}
