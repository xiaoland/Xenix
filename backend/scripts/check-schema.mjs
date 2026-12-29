// Use Drizzle's own generator on a temporary copy. A valid history alone cannot detect a missing migration.
import { spawnSync } from 'node:child_process'
import { cpSync, mkdtempSync, readdirSync, rmSync } from 'node:fs'
import { resolve } from 'node:path'

const out = mkdtempSync('.schema-check-')
try {
  cpSync('drizzle', out, { recursive: true })
  const before = readdirSync(out).sort().join()
  const result = spawnSync(process.execPath, [
    resolve('node_modules/drizzle-kit/bin.cjs'), 'generate', '--dialect=postgresql',
    '--schema=src/schema.ts', '--out=' + out, '--name=uncommitted',
  ], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 60_000 })
  if (result.error || result.status !== 0 || readdirSync(out).sort().join() !== before ||
      !result.stdout.includes('No schema changes')) {
    process.stderr.write(result.stdout + result.stderr)
    throw new Error('Schema and migration snapshots disagree. Run pnpm db:generate and review the SQL.')
  }
} finally {
  rmSync(out, { recursive: true, force: true })
}
