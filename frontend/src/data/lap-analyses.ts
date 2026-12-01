import type { FeaturedLap, LapAnalysis, LapRecord } from '@/lib/types'
import { LAP_ANALYSIS_LOADERS } from './generated/laps/index'
import pickers from './generated/laps/pickers.json'

// Laps built from official timing by backend/pipeline/cv/export_lap.py --all:
// generated/laps/analyses/<driver slug>.json holds that driver's lap pages (loaded on
// demand through the generated index.ts), pickers.json each driver's lap picker.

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

export const OFFICIAL_LAP_PICKERS = pickers as unknown as Record<string, OfficialLapPicker>

/** One lap's analysis, loading only that driver's laps. */
export async function getOfficialLapAnalysis(driverSlug: string, lapId: string): Promise<LapAnalysis | undefined> {
  const load = LAP_ANALYSIS_LOADERS[driverSlug]
  if (!load) return undefined
  const laps = (await load()) as Record<string, LapAnalysis>
  return laps[lapId]
}
