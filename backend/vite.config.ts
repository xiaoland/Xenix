import { defineConfig } from 'vite'

export default defineConfig({
  build: {
    ssr: true,
    target: 'node22',
    rollupOptions: {
      input: { server: 'src/server.ts', migrate: 'src/migrate.ts' },
      output: { entryFileNames: '[name].js' },
    },
  },
})
