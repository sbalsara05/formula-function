import { notFound, redirect } from 'next/navigation'
import LapPickerPage from '@/components/driver/LapPickerPage'
import {
  vettel,
  vettelFeaturedLaps,
  vettelLapRecords,
} from '@/data/mock/drivers'
import { OFFICIAL_LAP_PICKERS } from '@/data/lap-analyses'
import { CURRENT_F1_DRIVERS, DRIVER_GRID_SLUG } from '@/data/f1-current-grid'
import { VENUE_TRACK_PATHS } from '@/data/mock/venues'
import type { Series } from '@/lib/types'

const SERIES_MAP: Record<string, Series> = {
  '1': 'f1',
  '2': 'f2',
  '3': 'f3',
}

const ENTITY_COLOR_HEX: Record<string, string> = {
  vettel: '#1E3A8A',
  leclerc: '#DC0000',
  ferrari: '#DC0000',
  redbull: '#1E3A8A',
  prema: '#E8001C',
}

interface LapBundle {
  driverName: string
  driverShortName: string
  driverId: string
  entityHex: string
  totalLaps: number
  featuredLaps: typeof vettelFeaturedLaps
  lapRecords: typeof vettelLapRecords
  eraChips?: string[]
  intro?: string
  introSub?: string
  featuredCaption?: string
}

const LAP_REGISTRY: Partial<Record<Series, Record<string, LapBundle>>> = {
  f1: {
    vettel: {
      driverName: vettel.name,
      driverShortName: vettel.shortName,
      driverId: vettel.id,
      entityHex: ENTITY_COLOR_HEX[vettel.entityColor] ?? '#888',
      totalLaps: 847,
      featuredLaps: vettelFeaturedLaps,
      lapRecords: vettelLapRecords,
    },
    // Drivers with laps built from official timing (backend/pipeline/cv/export_lap.py --all).
    // Cards use the venues page's track outline for the circuit when the site has one, so a
    // track looks the same everywhere; otherwise the lap's own official-position outline.
    ...Object.fromEntries(
      Object.entries(OFFICIAL_LAP_PICKERS).map(([slug, p]) => [slug, {
        ...p,
        driverId: slug,
        featuredLaps: p.featuredLaps.map(lap => {
          const venuePath = lap.venueSlug ? VENUE_TRACK_PATHS[lap.venueSlug] : undefined
          return venuePath ? { ...lap, svgPath: venuePath } : lap
        }),
      }]),
    ),
  },
}

export default async function LapsRoute({
  params,
}: {
  params: Promise<{ series: string; slug: string }>
}) {
  const { series: seriesParam, slug } = await params

  const series = SERIES_MAP[seriesParam]
  if (!series) notFound()

  // Driver pages link with the driver's internal id (e.g. max_verstappen); lap pages live
  // under the site slug (verstappen). Send aliases to the canonical address.
  const canonical = DRIVER_GRID_SLUG[slug.toLowerCase()]
  if (canonical) redirect(`/f/${seriesParam}/driver/${canonical}/laps`)

  let bundle = LAP_REGISTRY[series]?.[slug.toLowerCase()]
  if (!bundle && series === 'f1') {
    // A driver on the site with no synced laps yet: an empty picker instead of a 404.
    const grid = CURRENT_F1_DRIVERS.find(d => d.slug === slug.toLowerCase())
    if (grid) {
      const short = grid.name.split(' ').slice(-1)[0]
      bundle = {
        driverName: grid.name,
        driverShortName: short,
        driverId: grid.slug,
        entityHex: grid.color,
        totalLaps: 0,
        featuredLaps: [],
        lapRecords: [],
        eraChips: [],
        intro: `No ${short} laps are synced to official timing yet. Laps appear here once a pole-lap video of theirs has been matched to OpenF1 car data.`,
        introSub: 'CV PIPELINE · OFFICIAL TIMING VIA OPENF1',
      }
    }
  }
  if (!bundle) notFound()

  return (
    <LapPickerPage
      {...bundle}
      series={series}
      seriesNum={seriesParam}
    />
  )
}
