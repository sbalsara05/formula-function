import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { fetchJolpica, jolpicaJson } from './jolpica-fetch.ts'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('fetchJolpica', () => {
  it('retries a 403 and returns the later successful body', async () => {
    const calls: Array<{ cache?: string; next?: { revalidate: number } }> = []
    const fetchImpl: typeof fetch = async (_url, init) => {
      calls.push({
        cache: init?.cache,
        next: (init as { next?: { revalidate: number } } | undefined)?.next,
      })
      if (calls.length === 1) return new Response('', { status: 403 })
      return jsonResponse(200, { MRData: { total: '9' } })
    }

    const data = await jolpicaJson<{ MRData: { total: string } }>(
      'https://api.jolpi.ca/ergast/f1/drivers/webber/results/1.json?limit=1',
      86400,
      fetchImpl,
    )

    assert.equal(data?.MRData.total, '9')
    assert.equal(calls.length, 2)
    assert.equal(calls[0]?.next?.revalidate, 86400)
    assert.equal(calls[1]?.cache, 'no-store')
  })

  it('does not retry a 404', async () => {
    let calls = 0
    const fetchImpl: typeof fetch = async () => {
      calls += 1
      return new Response('', { status: 404 })
    }

    const res = await fetchJolpica('https://api.jolpi.ca/ergast/f1/drivers/missing.json', 86400, fetchImpl)
    assert.equal(res?.status, 404)
    assert.equal(calls, 1)
  })
})
