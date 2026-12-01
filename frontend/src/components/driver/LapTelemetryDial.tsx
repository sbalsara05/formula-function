'use client'

import { useMemo } from 'react'

/** One car-data reading: [lap seconds, km/h, throttle %, brake 0/1, gear, rpm, DRS code]. */
export type TelemetrySample = [number, number, number, number, number, number, number]

const C = 150
const R_SPEED = 118
const R_INPUT = 92
const START = 135 // degrees, bottom-left; the speed ring sweeps clockwise to bottom-right
const SWEEP = 270
const MAX_KMH = 360
const THROTTLE_ARC: [number, number] = [150, 248] // left side, filling upward
const BRAKE_ARC: [number, number] = [390, 292] // right side, filling upward
const THROTTLE = '#5FB87C' // same colours as the input traces below
const BRAKE = '#FF1E56'
const TRACK = '#1c1c1c'

function point(r: number, deg: number): [number, number] {
  const a = (deg * Math.PI) / 180
  return [C + r * Math.cos(a), C + r * Math.sin(a)]
}

function arc(r: number, a0: number, a1: number): string {
  if (Math.abs(a1 - a0) < 0.01) return ''
  const [x0, y0] = point(r, a0)
  const [x1, y1] = point(r, a1)
  const large = Math.abs(a1 - a0) > 180 ? 1 : 0
  const sweep = a1 > a0 ? 1 : 0
  return `M${x0.toFixed(2)} ${y0.toFixed(2)} A${r} ${r} 0 ${large} ${sweep} ${x1.toFixed(2)} ${y1.toFixed(2)}`
}

/** Speed, throttle and RPM interpolated between readings; brake, gear and DRS held at the last one. */
function sampleAt(samples: TelemetrySample[], t: number): TelemetrySample {
  if (t <= samples[0][0]) return samples[0]
  const last = samples[samples.length - 1]
  if (t >= last[0]) return last
  let lo = 0
  let hi = samples.length - 1
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (samples[mid][0] <= t) lo = mid
    else hi = mid
  }
  const a = samples[lo]
  const b = samples[hi]
  const f = (t - a[0]) / (b[0] - a[0])
  return [t, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3], a[4], a[5] + (b[5] - a[5]) * f, a[6]]
}

/**
 * Live telemetry dial for the lap replay: speed on the outer ring (team colour), throttle and
 * brake on the inner arcs, RPM and gear in the centre. Follows the replay position (`pct`).
 * Official brake data is on/off only, so the brake arc is either full or empty. The DRS light
 * is shown only when the lap has DRS data (2026 cars have no DRS).
 */
export default function LapTelemetryDial({
  samples,
  pct,
  lapS,
  color,
}: {
  samples: TelemetrySample[]
  pct: number
  lapS: number
  color: string
}) {
  const hasDrs = useMemo(() => samples.some((s) => s[6] >= 8), [samples])
  const ticks = useMemo(
    () =>
      Array.from({ length: MAX_KMH / 60 + 1 }, (_, i) => {
        const kmh = i * 60
        const a = START + (SWEEP * kmh) / MAX_KMH
        const [x0, y0] = point(R_SPEED + 7, a)
        const [x1, y1] = point(R_SPEED + 12, a)
        const [lx, ly] = point(R_SPEED + 22, a)
        return { kmh, x0, y0, x1, y1, lx, ly }
      }),
    [],
  )
  if (!samples.length) return null

  const [, kmh, throttle, brake, gear, rpm, drs] = sampleAt(samples, (pct / 100) * lapS)
  const drsOpen = drs >= 10
  const drsArmed = drs === 8
  const mono = 'var(--font-mono)'

  return (
    <svg viewBox="0 0 300 300" style={{ width: '100%', height: '100%', display: 'block' }} role="img"
      aria-label={`${Math.round(kmh)} km/h, gear ${gear}, throttle ${Math.round(throttle)}%${brake ? ', braking' : ''}`}>
      <path d={arc(R_SPEED, START, START + SWEEP)} stroke={TRACK} strokeWidth={5} fill="none" />
      <path d={arc(R_SPEED, START, START + (SWEEP * Math.min(kmh, MAX_KMH)) / MAX_KMH)} stroke={color} strokeWidth={5} fill="none" />
      {ticks.map((t) => (
        <g key={t.kmh}>
          <line x1={t.x0} y1={t.y0} x2={t.x1} y2={t.y1} stroke="#444" strokeWidth={1} />
          <text x={t.lx} y={t.ly + 3} textAnchor="middle" fontSize={9} fontFamily={mono} fill="#666">{t.kmh}</text>
        </g>
      ))}

      <path d={arc(R_INPUT, THROTTLE_ARC[0], THROTTLE_ARC[1])} stroke={TRACK} strokeWidth={4} fill="none" />
      <path d={arc(R_INPUT, THROTTLE_ARC[0], THROTTLE_ARC[0] + ((THROTTLE_ARC[1] - THROTTLE_ARC[0]) * throttle) / 100)}
        stroke={THROTTLE} strokeWidth={4} fill="none" />
      <path d={arc(R_INPUT, BRAKE_ARC[0], BRAKE_ARC[1])} stroke={TRACK} strokeWidth={4} fill="none" />
      {brake ? <path d={arc(R_INPUT, BRAKE_ARC[0], BRAKE_ARC[1])} stroke={BRAKE} strokeWidth={4} fill="none" /> : null}
      <text x={72} y={214} fontSize={8} fontFamily={mono} letterSpacing={1.5} fill={THROTTLE} opacity={0.8}>THR</text>
      <text x={228} y={214} textAnchor="end" fontSize={8} fontFamily={mono} letterSpacing={1.5} fill={BRAKE} opacity={0.8}>BRK</text>

      <text x={C} y={140} textAnchor="middle" fontSize={52} fontWeight={500} fill="#fff" fontFamily="var(--font-sans)">{Math.round(kmh)}</text>
      <text x={C} y={157} textAnchor="middle" fontSize={9} fontFamily={mono} letterSpacing={2} fill="#777">KM/H</text>
      <text x={C} y={184} textAnchor="middle" fontSize={15} fontFamily={mono} fill="#ccc">{Math.round(rpm).toLocaleString('en-US')}</text>
      <text x={C} y={197} textAnchor="middle" fontSize={8} fontFamily={mono} letterSpacing={2} fill="#666">RPM</text>
      {hasDrs ? (
        <g>
          <rect x={130} y={208} width={40} height={15} rx={3} fill={drsOpen ? THROTTLE : 'none'} stroke={drsOpen ? THROTTLE : drsArmed ? '#777' : '#333'} />
          <text x={C} y={219} textAnchor="middle" fontSize={8} fontFamily={mono} letterSpacing={1.5} fill={drsOpen ? '#04210f' : drsArmed ? '#aaa' : '#555'}>DRS</text>
        </g>
      ) : null}
      <text x={C - 6} y={252} textAnchor="end" fontSize={8} fontFamily={mono} letterSpacing={2} fill="#777">GEAR</text>
      <text x={C} y={255} fontSize={22} fontFamily={mono} fill="#fff">{gear}</text>
    </svg>
  )
}
