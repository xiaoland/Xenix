import { build } from 'esbuild'
import { createHash } from 'node:crypto'
import { readFileSync, mkdirSync } from 'node:fs'

const outdir = 'dist/services'
mkdirSync(outdir, { recursive: true })
const revision = process.env.GITHUB_SHA?.slice(0, 16)
if (revision && !/^[0-9a-f]{16}$/.test(revision)) throw new Error('Invalid Git revision')
const identity = revision ? `process.env.XENIX_REVISION="${revision}";` : ''
for (const name of ['server', 'migrate', 'review', 'edge', 'gateway-pricing', 'jinshuju-reader']) {
  const outfile = outdir + '/' + name + '.mjs'
  await build({
    entryPoints: ['src/' + name + '.ts'], outfile, platform: 'node', target: 'node22',
    bundle: true, format: 'esm', minify: true, sourcemap: false,
    banner: { js: identity + 'import { createRequire as _req } from "node:module"; const require = _req(import.meta.url);' },
    external: ['pg-native', 'cloudflare:sockets'],
  })
  console.log(name, createHash('sha256').update(readFileSync(outfile)).digest('hex'))
}
