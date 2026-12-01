import { get } from '@vercel/blob'
import type { NextRequest } from 'next/server'

// Streams a lap's onboard video from the project's private Vercel Blob store.
//
// Personal viewing only. The store is private, so blobs have no public URL; this route is
// the only way in, and it is only reachable through the deployment, which is behind Vercel
// Authentication ("All Deployments"). If that protection is ever turned off, this route
// would serve the videos to anyone: delete the route or the store first.
//
// Videos are uploaded by scripts/upload-lap-videos.mjs as lap-videos/<lapId>.mp4.
// Not under /api: the root vercel.json sends every /api/* request to the FastAPI backend.

const LAP_ID = /^[a-z0-9-]+$/

export async function GET(request: NextRequest, ctx: RouteContext<'/media/lap-video/[lapId]'>) {
  const { lapId } = await ctx.params
  if (!LAP_ID.test(lapId)) return new Response('Not found', { status: 404 })

  // Forward Range so the browser can seek without downloading the whole file.
  const range = request.headers.get('range')
  const result = await get(`lap-videos/${lapId}.mp4`, {
    access: 'private',
    headers: range ? { range } : undefined,
  })
  if (!result || result.statusCode !== 200) return new Response('Not found', { status: 404 })

  const headers = new Headers({
    'Content-Type': 'video/mp4',
    'Accept-Ranges': 'bytes',
    'Cache-Control': 'private, no-store',
    'X-Content-Type-Options': 'nosniff',
  })
  for (const name of ['content-length', 'content-range', 'etag', 'last-modified']) {
    const value = result.headers.get(name)
    if (value) headers.set(name, value)
  }
  const status = result.headers.get('content-range') ? 206 : 200
  return new Response(result.stream, { status, headers })
}
