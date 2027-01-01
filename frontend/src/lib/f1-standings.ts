import {
  jolpicaStandingsList,
  jolpicaStandingsSeason,
  previousJolpicaSeason,
} from '@/lib/jolpica-season'

export interface DriverStandingRow {
  position: number
  driverId: string
  firstName: string
  lastName: string
  nationality: string
  permanentNumber?: string
  constructorId: string
  constructorName: string
  points: string
  wins: string
}

export interface ConstructorStandingRow {
  position: number
  constructorId: string
  name: string
  nationality: string
  points: string
  wins: string
}

export interface LiveStandings {
  season: string
  round: string
  driverStandings: DriverStandingRow[]
  constructorStandings: ConstructorStandingRow[]
}

type StandingsPayloads = {
  dData: unknown
  cData: unknown
}

async function fetchStandingsPayloads(season: string): Promise<StandingsPayloads | null> {
  const [dRes, cRes] = await Promise.all([
    fetch(`https://api.jolpi.ca/ergast/f1/${season}/driverstandings.json?limit=100`, { next: { revalidate: 300 } }),
    fetch(`https://api.jolpi.ca/ergast/f1/${season}/constructorstandings.json?limit=100`, { next: { revalidate: 300 } }),
  ])
  if (!dRes.ok || !cRes.ok) return null
  const [dData, cData] = await Promise.all([dRes.json(), cRes.json()])
  return { dData, cData }
}

function parseLiveStandings(payloads: StandingsPayloads): LiveStandings | null {
  const dList = jolpicaStandingsList(payloads.dData)
  const cList = jolpicaStandingsList(payloads.cData)
  if (!dList || !cList) return null

  const season = String(dList.season ?? '')
  const round = String(dList.round ?? '')

  const driverStandings: DriverStandingRow[] = ((dList.DriverStandings as unknown[]) ?? []).map((row) => {
    const s = row as Record<string, unknown>
    const d = s.Driver as Record<string, string>
    const c = (s.Constructors as Array<Record<string, string>>)?.[0]
    return {
      position: parseInt(s.position as string),
      driverId: d?.driverId ?? '',
      firstName: d?.givenName ?? '',
      lastName: d?.familyName ?? '',
      nationality: d?.nationality ?? '',
      permanentNumber: d?.permanentNumber,
      constructorId: c?.constructorId ?? '',
      constructorName: c?.name ?? '',
      points: s.points as string,
      wins: s.wins as string,
    }
  })

  const constructorStandings: ConstructorStandingRow[] = ((cList.ConstructorStandings as unknown[]) ?? []).map((row) => {
    const s = row as Record<string, unknown>
    const c = s.Constructor as Record<string, string>
    return {
      position: parseInt(s.position as string),
      constructorId: c?.constructorId ?? '',
      name: c?.name ?? '',
      nationality: c?.nationality ?? '',
      points: s.points as string,
      wins: s.wins as string,
    }
  })

  return { season, round, driverStandings, constructorStandings }
}

export async function fetchLiveStandings(): Promise<LiveStandings | null> {
  try {
    const current = await fetchStandingsPayloads('current')
    if (!current) return null
    const parsed = parseLiveStandings(current)
    if (parsed) return parsed

    // Offseason: Jolpica `current` is the next year and StandingsLists is empty.
    const previous = previousJolpicaSeason(
      jolpicaStandingsSeason(current.dData)
        ?? jolpicaStandingsSeason(current.cData)
        ?? new Date().getFullYear(),
    )
    if (!previous) return null
    const fallback = await fetchStandingsPayloads(previous)
    if (!fallback) return null
    return parseLiveStandings(fallback)
  } catch {
    return null
  }
}

export const CONSTRUCTOR_COLORS: Record<string, string> = {
  ferrari: '#DC0000', mclaren: '#FF8000', mercedes: '#00D2BE', red_bull: '#1E3A8A',
  williams: '#005AFF', aston_martin: '#006F62', alpine: '#0090FF', haas: '#B6BABD',
  sauber: '#52E252', audi: '#BB1C2A', rb: '#6692FF', cadillac: '#C8A96E',
}
