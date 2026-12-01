import type { FeaturedLap, LapAnalysis, LapRecord } from '@/lib/types'
import analyses from './generated/laps/analyses.json'
import pickers from './generated/laps/pickers.json'

// Laps built from official timing by backend/pipeline/cv/export_lap.py --all:
// analyses.json holds every lap page ({driver slug: {lap id: LapAnalysis}}),
// pickers.json the lap picker for each driver.

export interface OfficialLapPicker {
  driverName: string
  driverShortName: string
  entityHex: string
  totalLaps: number
  eraChips: string[]
  intro: string
  introSub: string
  featuredCaption: string
  featuredLaps: FeaturedLap[]
  lapRecords: LapRecord[]
}

export const OFFICIAL_LAP_ANALYSES = analyses as unknown as Record<string, Record<string, LapAnalysis>>
export const OFFICIAL_LAP_PICKERS = pickers as unknown as Record<string, OfficialLapPicker>
