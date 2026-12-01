'use client'

import { useLayoutEffect, useRef, useState } from 'react'

type Frame = { viewBox: string; rotate: number; cx: number; cy: number }

/**
 * Track outline for a lap picker card, fitted the same way as the venues page
 * (components/venue/VenueCardTrack): padded to its own bounding box and rotated 90°
 * when taller than wide, so the long axis reads horizontally. The glow is on the
 * line itself, in the team colour.
 */
export default function LapCardTrack({
  d,
  color,
  strokeWidth = 2,
}: {
  d: string
  color: string
  strokeWidth?: number
}) {
  const pathRef = useRef<SVGPathElement>(null)
  const [frame, setFrame] = useState<Frame | null>(null)

  useLayoutEffect(() => {
    const b = pathRef.current?.getBBox()
    if (!b || !b.width || !b.height) return
    const pad = Math.max(b.width, b.height) * 0.06
    const cx = b.x + b.width / 2
    const cy = b.y + b.height / 2
    if (b.height > b.width * 1.05) {
      // After rotate(90), the extents swap around the centre.
      setFrame({
        viewBox: `${cx - b.height / 2 - pad} ${cy - b.width / 2 - pad} ${b.height + pad * 2} ${b.width + pad * 2}`,
        rotate: 90, cx, cy,
      })
    } else {
      setFrame({ viewBox: `${b.x - pad} ${b.y - pad} ${b.width + pad * 2} ${b.height + pad * 2}`, rotate: 0, cx, cy })
    }
  }, [d])

  return (
    <svg
      aria-hidden="true"
      viewBox={frame?.viewBox ?? '0 0 500 500'}
      preserveAspectRatio="xMidYMid meet"
      style={{
        display: 'block', width: '100%', height: '100%', overflow: 'visible',
        opacity: frame ? 1 : 0,
        filter: `drop-shadow(0 0 2px ${color}) drop-shadow(0 0 7px ${color}88)`,
      }}
    >
      <g transform={frame?.rotate ? `rotate(${frame.rotate} ${frame.cx} ${frame.cy})` : undefined}>
        <path
          ref={pathRef}
          d={d}
          fill="none"
          stroke={color}
          strokeWidth={strokeWidth}
          vectorEffect="non-scaling-stroke"
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      </g>
    </svg>
  )
}
