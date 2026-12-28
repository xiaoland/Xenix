import { defineConfig } from 'vite'

export default defineConfig(({ mode }) => ({
  build: {
    ssr: true,
    target: 'node22',
    rollupOptions: {
      input: {
        server: 'src/server.ts', migrate: 'src/migrate.ts', review: 'src/review.ts', contract: 'contract/index.ts',
        ...(mode === 'test' ? { 'test-support': 'tests/support.ts' } : {}),
      },
      output: { entryFileNames: '[name].js' },
    },
  },
}))
