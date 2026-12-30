import { build } from 'esbuild'
import { createHash } from 'node:crypto'
import { readFileSync, mkdirSync } from 'node:fs'

import { options, services } from './build-options.mjs'

const component = process.argv[2]
const entries = component ? services.entrypoints[component] : [...Object.values(services.entrypoints).flat(), 'gateway-pricing']
if (!entries) throw new Error('Expected a known service')
const outdir = 'dist/services'
mkdirSync(outdir, { recursive: true })
const revision = process.env.GITHUB_SHA?.slice(0, 16)
if (revision && !/^[0-9a-f]{16}$/.test(revision)) throw new Error('Invalid Git revision')
const identity = revision ? `process.env.XENIX_REVISION="${revision}";` : ''
for (const name of entries) {
  const outfile = outdir + '/' + name + '.mjs'
  await build({
    ...options, entryPoints: ['src/' + name + '.ts'], outfile,
    banner: { js: identity + 'import { createRequire as _req } from "node:module"; const require = _req(import.meta.url);' },
  })
  console.log(name, createHash('sha256').update(readFileSync(outfile)).digest('hex'))
}
