import { build } from 'esbuild'
import { createHash } from 'node:crypto'
import { readFileSync, mkdirSync } from 'node:fs'

const outdir = 'dist/staging'
mkdirSync(outdir, { recursive: true })
for (const name of ['server', 'migrate', 'review', 'edge', 'gateway-pricing', 'jinshuju-reader']) {
  const outfile = outdir + '/' + name + '.mjs'
  await build({
    entryPoints: ['src/' + name + '.ts'], outfile, platform: 'node', target: 'node22',
    bundle: true, format: 'esm', minify: true, sourcemap: false,
    banner: { js: 'import { createRequire as _req } from "node:module"; const require = _req(import.meta.url);' },
    external: ['pg-native', 'cloudflare:sockets'],
  })
  console.log(name, createHash('sha256').update(readFileSync(outfile)).digest('hex'))
}
