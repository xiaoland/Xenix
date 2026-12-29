import { build } from 'esbuild'
import { readFileSync } from 'node:fs'

export const services = JSON.parse(readFileSync(new URL('../services.json', import.meta.url)))

export const options = {
  platform: 'node', target: 'node22', bundle: true, format: 'esm', minify: true, sourcemap: false,
  external: ['pg-native', 'cloudflare:sockets'],
}

// Check actual bundled runtime edges. Type-only imports don't enlarge a deployment.
export async function checkServiceInputs() {
  for (const [service, entries] of Object.entries(services.entrypoints)) {
    const result = await build({ ...options, entryPoints: entries.map(entry => 'src/' + entry + '.ts'),
      outdir: 'dist', metafile: true, write: false })
    for (const output of Object.values(result.metafile.outputs)) {
      for (const [path, { bytesInOutput }] of Object.entries(output.inputs)) {
        if (!bytesInOutput || !path.startsWith('src/')) continue
        const input = path.slice(4)
        const edge = services.gatewayOnly.includes(input)
        if (!services.shared.includes(input) && edge !== (service === 'gateway')) {
          throw new Error(service + ' depends on an undeclared runtime input: ' + path)
        }
      }
    }
  }
}
