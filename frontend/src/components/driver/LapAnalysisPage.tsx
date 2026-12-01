'use client'

import { useState, useMemo, useEffect, useRef } from 'react'
import Link from 'next/link'
import type { LapAnalysis } from '@/lib/types'
import LapTelemetryDial from './LapTelemetryDial'

interface Props {
  analysis: LapAnalysis
  driverName: string
  driverShortName: string
  driverId: string
  series: string
  seriesNum: string
  entityHex: string
}

const CORNER_LABELS: [number, number, string][] = [
  [0, 10, 'START/FINISH'],
  [10, 25, 'T1–2 ESSES'],
  [25, 40, 'DEGNER COMPLEX'],
  [40, 55, 'HAIRPIN'],
  [55, 70, 'SPOON CURVE'],
  [70, 85, '130R'],
  [85, 100, 'CHICANE · FINISH'],
]

const TRACK_DOT_KEYFRAMES: [number, { cx: number; cy: number }][] = [
  [0, { cx: 40, cy: 170 }],
  [10, { cx: 135, cy: 162 }],
  [25, { cx: 220, cy: 88 }],
  [40, { cx: 170, cy: 168 }],
  [55, { cx: 200, cy: 182 }],
  [70, { cx: 335, cy: 95 }],
  [85, { cx: 200, cy: 194 }],
  [100, { cx: 40, cy: 170 }],
]

function getCornerLabel(pct: number, labels: [number, number, string][] = CORNER_LABELS): string {
  for (const [lo, hi, label] of labels) {
    if (pct >= lo && pct <= hi) return label
  }
  return labels === CORNER_LABELS ? 'START/FINISH' : labels[0]?.[2] ?? ''
}

// Car position at a % of lap time from official position samples (sorted by pct).
type CornerMarker = { pct: number; turn: string; name?: string }

// The corner label shows from 1 s before the car reaches the corner until 1.2 s after.
const CORNER_LEAD_S = 1.0
const CORNER_HOLD_S = 1.2

/** The corner the car is at (nearest marker inside the show window), or null. */
function cornerAt(markers: CornerMarker[] | undefined, pct: number, lapMs: number): CornerMarker | null {
  if (!markers?.length || !lapMs) return null
  const lead = (CORNER_LEAD_S * 1000 / lapMs) * 100
  const hold = (CORNER_HOLD_S * 1000 / lapMs) * 100
  let best: CornerMarker | null = null
  for (const m of markers) {
    const d = pct - m.pct
    if (d >= -lead && d <= hold && (!best || Math.abs(d) < Math.abs(pct - best.pct))) best = m
  }
  return best
}

function cornerText(c: CornerMarker): string {
  return c.name ? `T${c.turn} · ${c.name.toUpperCase()}` : `T${c.turn}`
}

function pointAt(points: { pct: number; x: number; y: number }[], pct: number): { cx: number; cy: number } {
  if (pct <= points[0].pct) return { cx: points[0].x, cy: points[0].y }
  for (let i = 0; i < points.length - 1; i++) {
    const a = points[i], b = points[i + 1]
    if (pct >= a.pct && pct <= b.pct) {
      const t = b.pct === a.pct ? 0 : (pct - a.pct) / (b.pct - a.pct)
      return { cx: a.x + (b.x - a.x) * t, cy: a.y + (b.y - a.y) * t }
    }
  }
  const last = points[points.length - 1]
  return { cx: last.x, cy: last.y }
}

function interpolateDot(pct: number): { cx: number; cy: number } {
  const frames = TRACK_DOT_KEYFRAMES
  for (let i = 0; i < frames.length - 1; i++) {
    const [a, posA] = frames[i]
    const [b, posB] = frames[i + 1]
    if (pct >= a && pct <= b) {
      const t = (pct - a) / (b - a)
      return {
        cx: posA.cx + (posB.cx - posA.cx) * t,
        cy: posA.cy + (posB.cy - posA.cy) * t,
      }
    }
  }
  return frames[frames.length - 1][1]
}

function formatTime(ms: number): string {
  const totalMs = Math.round(ms)
  const minutes = Math.floor(totalMs / 60000)
  const seconds = Math.floor((totalMs % 60000) / 1000)
  const millis = totalMs % 1000
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${String(millis).padStart(3, '0')}`
}

export default function LapAnalysisPage({
  analysis,
  driverName,
  driverShortName,
  driverId,
  series,
  seriesNum,
  entityHex,
}: Props) {
  const [scrubPct, setScrubPct] = useState(35)
  const [playing, setPlaying] = useState(false)
  const lastFrame = useRef<number | null>(null)
  const source = analysis.source

  // Personal viewing only. In `npm run dev` a real lap plays a local copy of its video from
  // public/local-videos/<lapId>.mp4 (git-ignored). On the deployed site, which is behind Vercel
  // Authentication, it streams from the private Blob store via /media/lap-video/<lapId>.
  // The video then drives the replay. If the video fails to load, the YouTube link panel is shown.
  const videoRef = useRef<HTMLVideoElement>(null)
  const [localVideo, setLocalVideo] = useState(!!source?.videoUrl)
  const videoSrc = process.env.NODE_ENV === 'development'
    ? `/local-videos/${analysis.lapId}.mp4`
    : `/media/lap-video/${analysis.lapId}`
  const noVideo = !!source && !source.videoUrl
  const lapStartS = source?.lapStartVideoS ?? 0
  const seekToPct = (pct: number) => {
    setScrubPct(pct)
    const v = videoRef.current
    if (localVideo && v) v.currentTime = lapStartS + (pct / 100) * (analysis.lapTimeMs / 1000)
  }

  // With a local video, follow its clock: the dot, playhead and readouts track the picture.
  useEffect(() => {
    if (!localVideo) return
    let raf = 0
    const follow = () => {
      const v = videoRef.current
      if (v && !v.paused) {
        const pct = ((v.currentTime - lapStartS) / (analysis.lapTimeMs / 1000)) * 100
        setScrubPct(Math.min(100, Math.max(0, pct)))
      }
      raf = requestAnimationFrame(follow)
    }
    raf = requestAnimationFrame(follow)
    return () => cancelAnimationFrame(raf)
  }, [localVideo, lapStartS, analysis.lapTimeMs])

  // ▶ PLAY runs the replay at real speed: the dot, playhead and readouts follow the lap.
  useEffect(() => {
    if (!playing || localVideo) { lastFrame.current = null; return }
    let raf = 0
    const step = (now: number) => {
      const dt = lastFrame.current === null ? 0 : now - lastFrame.current
      lastFrame.current = now
      let done = false
      setScrubPct((pct) => {
        const next = pct + (dt / analysis.lapTimeMs) * 100
        if (next >= 100) { done = true; return 100 }
        return next
      })
      if (done) setPlaying(false)
      else raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [playing, localVideo, analysis.lapTimeMs])

  const derived = useMemo(() => {
    const playheadX = (scrubPct / 100) * 800
    const elapsedMs = analysis.lapTimeMs * (scrubPct / 100)
    const currentTime = formatTime(elapsedMs)
    const cornerLabel = getCornerLabel(scrubPct, analysis.cornerLabels ?? CORNER_LABELS)
    const distance = Math.round((scrubPct / 100) * analysis.trackLengthM)
    const dotPos = analysis.trackPoints?.length ? pointAt(analysis.trackPoints, scrubPct) : interpolateDot(scrubPct)
    const corner = cornerAt(analysis.cornerMarkers, scrubPct, analysis.lapTimeMs)
    return { playheadX, currentTime, cornerLabel, distance, dotPos, corner }
  }, [scrubPct, analysis.lapTimeMs, analysis.trackLengthM, analysis.cornerLabels, analysis.trackPoints, analysis.cornerMarkers])
  const startPos = analysis.trackPoints?.length
    ? { cx: analysis.trackPoints[0].x, cy: analysis.trackPoints[0].y }
    : { cx: 40, cy: 230 }

  return (
    <div style={{ background: '#000', color: '#fff', margin: '-1rem -1.25rem', padding: 0, minHeight: '100vh', overflow: 'hidden', position: 'relative' }}>

      <div style={{
        padding: '1rem 1.75rem', display: 'flex', justifyContent: 'space-between',
        alignItems: 'center', borderBottom: '0.5px solid #1a1a1a',
        background: 'rgba(0,0,0,0.7)', position: 'relative', zIndex: 10,
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 20 }}>
          <Link href="/" style={{ textDecoration: 'none', color: 'inherit' }}>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 18, fontWeight: 500, letterSpacing: -0.5 }}>f(x)</span>
          </Link>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 1.5, color: '#666' }}>
            <Link href={`/f/${seriesNum}`} style={{ textDecoration: 'none', color: 'inherit' }}>f({seriesNum})</Link>
            <span style={{ color: '#333' }}>/</span>
            <Link href={`/f/${seriesNum}/drivers`} style={{ textDecoration: 'none', color: 'inherit' }}>DRIVERS</Link>
            <span style={{ color: '#333' }}>/</span>
            <Link href={`/f/${seriesNum}/driver/${driverId}`} style={{ textDecoration: 'none', color: '#666' }}>
              {driverShortName.toUpperCase()}
            </Link>
            <span style={{ color: '#333' }}>/</span>
            <span>ANALYZE</span>
            <span style={{ color: '#333' }}>/</span>
            <span style={{ color: '#aaa' }}>{analysis.breadcrumb ?? 'SUZUKA 2009 Q3'}</span>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          {!source && (
          <Link href={`/f/${seriesNum}/compare/laps/${analysis.lapId}/webber-suzuka-2009-q3`} style={{ textDecoration: 'none' }}>
            <button style={{
              background: 'transparent', border: '0.5px solid #FF1E56', color: '#FF1E56',
              fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 1,
              padding: '6px 12px', borderRadius: 4, cursor: 'pointer',
            }}>
              COMPARE WITH ANOTHER LAP ↗
            </button>
          </Link>
          )}
          <button style={{
            background: 'transparent', border: '0.5px solid #2a2a2a', color: '#aaa',
            fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 1,
            padding: '6px 12px', borderRadius: 4, cursor: 'pointer',
          }}>
            SHARE
          </button>
          <Link href={`/f/${seriesNum}/driver/${driverId}/laps`} style={{ textDecoration: 'none' }}>
            <button style={{
              background: 'transparent', border: '0.5px solid #2a2a2a', color: '#aaa',
              fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 1,
              padding: '6px 12px', borderRadius: 4, cursor: 'pointer',
            }}>
              ← BACK
            </button>
          </Link>
        </div>
      </div>

      <div style={{ padding: '3rem 1.75rem 1.5rem' }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 48, alignItems: 'start' }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
              <span style={{ width: 6, height: 6, borderRadius: '50%', background: entityHex, display: 'inline-block' }} />
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 2, color: '#aaa' }}>
                {source?.kicker ?? 'CV RECONSTRUCTION · SOURCE VIDEO AVAILABLE'}
              </span>
            </div>
            <p style={{ fontFamily: 'var(--font-mono)', fontSize: 14, color: '#888', margin: '0 0 10px', letterSpacing: 0.5 }}>
              {driverName}
            </p>
            <h1 style={{ fontSize: 48, fontWeight: 400, margin: '0 0 12px', letterSpacing: -1.5, lineHeight: 1, color: '#fff' }}>
              {analysis.headline}
            </h1>
            <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, color: '#888', margin: '0 0 20px', letterSpacing: 1.5 }}>
              {analysis.metaLine}
            </p>
            <p style={{ fontFamily: 'var(--font-serif)', fontStyle: 'italic', fontSize: 15, color: '#bbb', lineHeight: 1.7, margin: '0 0 10px' }}>
              "{analysis.narrative}"
            </p>
            <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1 }}>
              {source?.narrativeNote ?? 'RACE NARRATIVE · SECTOR-BY-SECTOR EDITORIAL ANALYSIS'}
            </p>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: '18px 20px' }}>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1.5, margin: '0 0 10px' }}>LAP TIME</p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 28, color: '#fff', margin: '0 0 4px', letterSpacing: -1 }}>
                {analysis.lapTimeFormatted}
              </p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#FFD700', letterSpacing: 1.5, margin: 0 }}>
                {analysis.lapTimeSub}
              </p>
            </div>
            <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: '18px 20px' }}>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1.5, margin: '0 0 10px' }}>VS TEAMMATE</p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 28, color: '#5FB87C', margin: '0 0 4px', letterSpacing: -1 }}>
                {analysis.vTeammate}
              </p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 1.5, margin: 0 }}>
                {analysis.vTeammateSub}
              </p>
            </div>
            <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: '18px 20px' }}>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1.5, margin: '0 0 10px' }}>TOP SPEED</p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 28, color: '#fff', margin: '0 0 4px', letterSpacing: -1 }}>
                {analysis.topSpeedKmh} <span style={{ fontSize: 12, color: '#666' }}>KM/H</span>
              </p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 1.5, margin: 0 }}>
                {analysis.topSpeedSub}
              </p>
            </div>
            <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: '18px 20px' }}>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1.5, margin: '0 0 10px' }}>AVG THROTTLE</p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 28, color: '#fff', margin: '0 0 4px', letterSpacing: -1 }}>
                {analysis.avgThrottlePct}<span style={{ fontSize: 12, color: '#666' }}>%</span>
              </p>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 1.5, margin: 0 }}>
                {analysis.avgThrottleSub}
              </p>
            </div>
          </div>
        </div>
      </div>

      <div style={{ padding: '2rem 1.75rem' }}>
        <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 2, color: '#FF1E56', margin: '0 0 20px' }}>THE RACING LINE</p>
        <div style={{ display: 'grid', gridTemplateColumns: '1.4fr 1fr', gap: 32 }}>
          <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: 24, position: 'relative' }}>
            <svg
              viewBox="0 0 400 300"
              style={{ width: '100%', height: 'auto', display: 'block' }}
              aria-hidden="true"
            >
              <defs>
                <linearGradient id="speedGrad" x1="0" y1="0" x2="1" y2="0">
                  <stop offset="0%" stopColor="#378ADD" />
                  <stop offset="40%" stopColor="#5FB87C" />
                  <stop offset="70%" stopColor="#FFD700" />
                  <stop offset="100%" stopColor="#FF1E56" />
                </linearGradient>
              </defs>
              {analysis.racingLineSegments ? (
                analysis.racingLineSegments.map((seg, i) => (
                  <path key={i} d={seg.d} stroke={seg.color} strokeWidth={2} fill="none" opacity={0.9} strokeLinecap="round" />
                ))
              ) : (
                <path
                  d={analysis.racingLinePath}
                  stroke="url(#speedGrad)"
                  strokeWidth={2}
                  fill="none"
                  opacity={0.85}
                />
              )}
              <circle
                cx={analysis.trackPoints?.length ? derived.dotPos.cx : 195}
                cy={analysis.trackPoints?.length ? derived.dotPos.cy : 125}
                r={4} fill="#fff"
              />
              <circle cx={startPos.cx} cy={startPos.cy} r={5} fill="#FFD700" />
              <text x={startPos.cx + 8} y={startPos.cy - 2} fill="#FFD700" fontSize={8} fontFamily="monospace" letterSpacing={1}>START/FINISH</text>
              <g>
                <rect x={295} y={270} width={100} height={22} fill="#080808" rx={3} />
                <circle cx={303} cy={281} r={3} fill="#378ADD" />
                <text x={310} y={284} fill="#aaa" fontSize={7} fontFamily="monospace">SLOW</text>
                <circle cx={335} cy={281} r={3} fill="#5FB87C" />
                <circle cx={355} cy={281} r={3} fill="#FFD700" />
                <circle cx={375} cy={281} r={3} fill="#FF1E56" />
                <text x={382} y={284} fill="#aaa" fontSize={7} fontFamily="monospace">FAST</text>
              </g>
            </svg>
          </div>

          <div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 20 }}>
              {analysis.sectors.map((sector) => (
                <div key={sector.label} style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 6, padding: '14px 16px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1.5 }}>{sector.label}</span>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: sector.positive ? '#5FB87C' : '#888', letterSpacing: 1 }}>{sector.status}</span>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 22, color: '#fff', letterSpacing: -0.5 }}>{sector.time}</span>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: sector.positive ? '#5FB87C' : '#888', letterSpacing: 0.5 }}>{sector.delta}</span>
                  </div>
                </div>
              ))}
            </div>
            <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 6, padding: '14px 16px' }}>
              <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1.5, margin: '0 0 8px' }}>OBSERVATION</p>
              <p style={{ fontSize: 12, color: '#aaa', lineHeight: 1.6, margin: 0 }}>{analysis.sectorObservation}</p>
            </div>
          </div>
        </div>
      </div>

      <div style={{ padding: '2rem 1.75rem' }}>
        <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 2, color: '#FF1E56', margin: '0 0 20px' }}>{noVideo ? 'REPLAY · OFFICIAL TELEMETRY' : 'SYNCED REPLAY · VIDEO + TELEMETRY'}</p>
        <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: 24, marginBottom: 24 }}>
          <div>
            <div style={{
              aspectRatio: '16/9',
              background: 'linear-gradient(135deg, #001030, #000814)',
              border: '0.5px solid #1a1a1a',
              borderRadius: 8,
              position: 'relative',
              overflow: 'hidden',
              boxShadow: '0 0 40px #1E3A8A55',
            }}>
              <div style={{ position: 'absolute', inset: 0, background: 'radial-gradient(ellipse at 50% 50%, #1E3A8A33 0%, transparent 70%)' }} />
              <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', flexDirection: 'column', gap: 10, padding: '0 24px', textAlign: 'center' }}>
                {localVideo && source ? (
                  <video
                    ref={videoRef}
                    src={videoSrc}
                    controls
                    playsInline
                    preload="auto"
                    onLoadedMetadata={(e) => {
                      e.currentTarget.currentTime = lapStartS + (scrubPct / 100) * (analysis.lapTimeMs / 1000)
                    }}
                    onPlay={() => setPlaying(true)}
                    onPause={() => setPlaying(false)}
                    onSeeked={(e) => {
                      const pct = ((e.currentTarget.currentTime - lapStartS) / (analysis.lapTimeMs / 1000)) * 100
                      setScrubPct(Math.min(100, Math.max(0, pct)))
                    }}
                    onError={() => setLocalVideo(false)}
                    style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain', background: '#000' }}
                  />
                ) : source?.videoUrl ? (
                  <>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 1.5 }}>
                      {(source.videoTitle ?? 'ONBOARD VIDEO').toUpperCase()}
                    </span>
                    <a href={source.videoUrl} target="_blank" rel="noopener noreferrer" style={{
                      fontFamily: 'var(--font-mono)', fontSize: 11, letterSpacing: 1.5, color: '#fff',
                      border: '0.5px solid #FF1E56', borderRadius: 4, padding: '8px 14px', textDecoration: 'none',
                    }}>
                      ▶ WATCH ON YOUTUBE ↗
                    </a>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1, lineHeight: 1.6 }}>
                      FORMULA 1 DOES NOT ALLOW THIS VIDEO TO BE EMBEDDED · LAP STARTS {source.lapStartVideoS.toFixed(2)} S IN
                    </span>
                  </>
                ) : noVideo ? (
                  <>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: '#666', letterSpacing: 2 }}>NO VIDEO FOR THIS LAP</span>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1, lineHeight: 1.6 }}>
                      SPEED, INPUTS AND RACING LINE FROM OFFICIAL TIMING · PRESS ▶ PLAY TO REPLAY THE LAP
                    </span>
                  </>
                ) : (
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: '#555', letterSpacing: 2 }}>◉ VIDEO EMBED</span>
                )}
              </div>
              <div style={{ position: 'absolute', top: 12, right: 12, display: 'flex', alignItems: 'center', gap: 6, background: 'rgba(0,0,0,0.7)', padding: '4px 10px', borderRadius: 4, border: '0.5px solid #2a2a2a' }}>
                <span style={{ width: 6, height: 6, borderRadius: '50%', background: '#5FB87C', display: 'inline-block' }} />
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#5FB87C', letterSpacing: 1.5 }}>{source?.placement ?? 'LIVE SYNC'}</span>
              </div>
            </div>
          </div>

          <div>
            <div style={{
              aspectRatio: '16/9',
              background: '#080808',
              border: '0.5px solid #1a1a1a',
              borderRadius: 8,
              position: 'relative',
              overflow: 'hidden',
            }}>
              {analysis.telemetrySamples?.length ? (
                // Map and live dial share the card: map on the left, dial on the right.
                <div style={{ position: 'absolute', top: 10, right: 8, bottom: 10, width: '46%', borderLeft: '0.5px solid #1a1a1a', paddingLeft: 6 }}>
                  <LapTelemetryDial
                    samples={analysis.telemetrySamples}
                    pct={scrubPct}
                    lapS={analysis.lapTimeMs / 1000}
                    color={entityHex}
                  />
                </div>
              ) : null}
              <svg
                viewBox="0 0 400 225"
                style={{
                  position: 'absolute', top: 0, left: 0, bottom: 0, height: '100%',
                  width: analysis.telemetrySamples?.length ? '54%' : '100%',
                }}
                aria-hidden="true"
              >
                <path
                  d={analysis.racingLinePath}
                  stroke="#333"
                  strokeWidth={1.5}
                  fill="none"
                  opacity={0.6}
                />
                <circle
                  cx={derived.dotPos.cx}
                  cy={derived.dotPos.cy}
                  r={5}
                  fill="#FF1E56"
                />
                <circle
                  cx={derived.dotPos.cx}
                  cy={derived.dotPos.cy}
                  r={10}
                  fill="none"
                  stroke="#FF1E56"
                  strokeWidth={1}
                  opacity={0.3}
                />
                {derived.corner && (
                  // Corner flash beside the dot: above it, or below near the top edge; kept inside the map.
                  <text
                    key={derived.corner.turn}
                    x={Math.min(Math.max(derived.dotPos.cx, 8), 392)}
                    y={derived.dotPos.cy < 30 ? derived.dotPos.cy + 26 : derived.dotPos.cy - 16}
                    textAnchor={derived.dotPos.cx > 300 ? 'end' : derived.dotPos.cx < 100 ? 'start' : 'middle'}
                    fontFamily="var(--font-mono)"
                    fontSize={12}
                    letterSpacing={1}
                    fill="#fff"
                    stroke="#080808"
                    strokeWidth={4}
                    paintOrder="stroke"
                  >
                    {cornerText(derived.corner)}
                  </text>
                )}
              </svg>
              <div style={{ position: 'absolute', bottom: 10, left: 12, right: analysis.telemetrySamples?.length ? '48%' : 12 }}>
                <p style={{ fontFamily: 'var(--font-mono)', fontSize: 8, color: '#555', letterSpacing: 1.5, margin: '0 0 3px' }}>◉ POSITION ON TRACK</p>
                <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, color: '#fff', letterSpacing: 1, margin: '0 0 2px' }}>
                  {derived.cornerLabel}{derived.corner && <span style={{ color: '#aaa' }}> · {cornerText(derived.corner)}</span>}
                </p>
                <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 0.5, margin: 0 }}>{derived.distance.toLocaleString()}m</p>
              </div>
            </div>
          </div>
        </div>

        <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: '16px 20px', marginBottom: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 16, marginBottom: 16 }}>
            <button
              onClick={() => {
                const v = videoRef.current
                if (localVideo && v) {
                  if (v.paused) {
                    if (scrubPct >= 100) seekToPct(0)
                    void v.play()
                  } else v.pause()
                  return
                }
                if (!playing && scrubPct >= 100) setScrubPct(0)
                setPlaying(!playing)
              }}
              style={{
                background: '#FF1E56', border: 'none', color: '#fff',
                fontFamily: 'var(--font-mono)', fontSize: 11, letterSpacing: 1,
                padding: '8px 16px', borderRadius: 4, cursor: 'pointer', flexShrink: 0,
              }}
            >
              {playing ? '❚❚ PAUSE' : '▶ PLAY'}
            </button>
            <input
              type="range"
              min={0}
              max={100}
              step={0.1}
              value={scrubPct}
              onChange={(e) => {
                if (!localVideo) setPlaying(false)
                seekToPct(parseFloat(e.target.value))
              }}
              style={{ flex: 1, accentColor: '#FF1E56', cursor: 'pointer' }}
            />
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: '#fff', flexShrink: 0 }}>
              {derived.currentTime}
            </span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: '#444', flexShrink: 0 }}>/</span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: '#666', flexShrink: 0 }}>
              {formatTime(analysis.lapTimeMs)}
            </span>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 0 }}>
            {analysis.telemetry.map((trace, idx) => (
              <div key={trace.label} style={{ borderTop: idx === 0 ? 'none' : '0.5px solid #111' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '6px 0 2px' }}>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: trace.color, letterSpacing: 1.5 }}>{trace.label}</span>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#444', letterSpacing: 1 }}>
                    {trace.label === 'SPEED' ? `${analysis.topSpeedKmh} KM/H PEAK` :
                     trace.label === 'THROTTLE' ? `${analysis.avgThrottlePct}% AVG` :
                     trace.label === 'BRAKE' ? 'ZONE DATA' : 'INPUT TRACE'}
                  </span>
                </div>
                <svg
                  viewBox="0 0 800 50"
                  preserveAspectRatio="none"
                  style={{ width: '100%', height: 36, display: 'block' }}
                  aria-hidden="true"
                >
                  <line x1={0} y1={trace.label === 'STEERING' ? 25 : 42} x2={800} y2={trace.label === 'STEERING' ? 25 : 42} stroke="#1a1a1a" strokeWidth={1} />
                  <path
                    d={trace.svgPath}
                    stroke={trace.color}
                    strokeWidth={1.5}
                    fill="none"
                  />
                  <line
                    x1={derived.playheadX}
                    y1={0}
                    x2={derived.playheadX}
                    y2={50}
                    stroke="#FF1E56"
                    strokeWidth={1}
                    opacity={trace.label === 'STEERING' ? 1 : 0.5}
                  />
                </svg>
              </div>
            ))}
          </div>
        </div>

        <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#444', letterSpacing: 0.5, margin: 0 }}>
          {source?.telemetryNote ?? 'TELEMETRY SHAPES RECONSTRUCTED FROM BROADCAST VIDEO ANALYSIS · NOT OFFICIAL F1 TIMING DATA'}
        </p>
      </div>

      <div style={{ padding: '2rem 1.75rem' }}>
        <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 2, color: '#FF1E56', margin: '0 0 20px' }}>NOTABLE MOMENTS</p>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12 }}>
          {analysis.moments.map((moment) => {
            const accentColor = moment.accent === 'gold' ? '#FFD700' : '#FF1E56'
            return (
              <div
                key={moment.id}
                onClick={() => {
                  if (!localVideo) setPlaying(false)
                  seekToPct(moment.jumpPct)
                }}
                style={{
                  background: '#080808',
                  border: '0.5px solid #1a1a1a',
                  borderLeft: `2px solid ${accentColor}`,
                  borderRadius: 6,
                  padding: '14px 16px',
                  cursor: 'pointer',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: accentColor, letterSpacing: 1.5 }}>
                    {moment.label}
                  </span>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 0.5 }}>
                    {moment.timestamp} · JUMP ↗
                  </span>
                </div>
                <p style={{ fontSize: 12, color: '#aaa', lineHeight: 1.6, margin: '0 0 8px' }}>{moment.description}</p>
                <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#666', letterSpacing: 0.5, margin: 0 }}>{moment.stat}</p>
              </div>
            )
          })}
        </div>
      </div>

      {/* Lap comparison is still mock-only: its links point at the 2009 Suzuka mock laps. */}
      {!source && (
      <div style={{ padding: '2rem 1.75rem' }}>
        <div style={{ background: '#080808', border: '0.5px solid #1a1a1a', borderRadius: 8, padding: '24px 28px' }}>
          <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, color: '#FF1E56', letterSpacing: 2, margin: '0 0 10px' }}>
            NEXT UP · COMPARE THIS LAP
          </p>
          <p style={{ fontSize: 14, color: '#ccc', margin: '0 0 14px', lineHeight: 1.6 }}>
            Overlay this lap against another to see exactly where time was gained or lost.
          </p>
          <p style={{ fontFamily: 'var(--font-mono)', fontSize: 10, color: '#666', letterSpacing: 0.5, margin: '0 0 20px' }}>
            SUGGESTED: VETTEL 2013 SUZUKA Q3 · WEBBER 2009 SUZUKA Q3 · HAMILTON 2009 SUZUKA Q3
          </p>
          <Link href={`/f/${seriesNum}/compare/laps/${analysis.lapId}/webber-suzuka-2009-q3`} style={{ textDecoration: 'none' }}>
            <button style={{
              background: 'transparent', border: '0.5px solid #FF1E56', color: '#FF1E56',
              fontFamily: 'var(--font-mono)', fontSize: 10, letterSpacing: 1.5,
              padding: '10px 20px', borderRadius: 4, cursor: 'pointer',
            }}>
              COMPARE ↗
            </button>
          </Link>
        </div>
      </div>
      )}

      <div style={{ padding: '1rem 1.75rem 2rem', borderTop: '0.5px solid #1a1a1a', textAlign: 'center' }}>
        {!noVideo && (
        <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#555', letterSpacing: 1, margin: '0 0 4px' }}>
          CV PIPELINE · {analysis.framesAnalyzed} FRAMES · PROCESSED IN {analysis.processingTimeS}s · VIDEO VIA {analysis.videoSource}
        </p>
        )}
        <p style={{ fontFamily: 'var(--font-mono)', fontSize: 9, color: '#444', letterSpacing: 0.5, margin: 0 }}>
          {source?.footer ?? 'TELEMETRY RECONSTRUCTED FROM BROADCAST VIDEO · NOT OFFICIAL F1 TIMING DATA'}
        </p>
      </div>

    </div>
  )
}
