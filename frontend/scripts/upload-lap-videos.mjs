// Uploads the local lap videos (public/local-videos/<lapId>.mp4) to the project's PRIVATE
// Vercel Blob store as lap-videos/<lapId>.mp4, one file at a time. Already-uploaded files are
// skipped, so the script can be re-run after a failure.
//
// Credentials: BLOB_STORE_ID and VERCEL_OIDC_TOKEN from the git-ignored file pulled with
//   npx vercel env pull .env.vercel.production --environment=production   (run in repo root)
// The OIDC token is short-lived; pull again if uploads fail with 403.
//
// Usage (from frontend/): node scripts/upload-lap-videos.mjs [path-to-env-file]

import { createReadStream, readdirSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { head, put, BlobNotFoundError } from '@vercel/blob'

const envFile = resolve(process.argv[2] ?? '../.env.vercel.production')
process.loadEnvFile(envFile)
if (!process.env.BLOB_STORE_ID || !process.env.VERCEL_OIDC_TOKEN) {
  console.error(`BLOB_STORE_ID or VERCEL_OIDC_TOKEN missing from ${envFile}`)
  process.exit(1)
}

const dir = resolve('public/local-videos')
const files = readdirSync(dir).filter((f) => /^[a-z0-9-]+\.mp4$/.test(f)).sort()
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

let uploaded = 0
let skipped = 0
for (const [i, file] of files.entries()) {
  const pathname = `lap-videos/${file}`
  const size = statSync(join(dir, file)).size
  const tag = `[${i + 1}/${files.length}] ${file} (${(size / 1e6).toFixed(1)} MB)`

  try {
    const existing = await head(pathname)
    if (existing.size === size) {
      console.log(`${tag} already uploaded, skipping`)
      skipped++
      continue
    }
  } catch (err) {
    if (!(err instanceof BlobNotFoundError)) throw err
  }

  const t0 = Date.now()
  await put(pathname, createReadStream(join(dir, file)), {
    access: 'private',
    contentType: 'video/mp4',
    multipart: true,
    allowOverwrite: true,
    addRandomSuffix: false,
  })
  uploaded++
  console.log(`${tag} uploaded in ${((Date.now() - t0) / 1000).toFixed(0)} s`)
  await sleep(1000)
}

console.log(`done: ${files.length} files, ${uploaded} uploaded, ${skipped} already there`)
