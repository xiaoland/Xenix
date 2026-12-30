// A maintenance connection only. Both callers create a random child database before running migrations.
export function testDatabase(env: NodeJS.ProcessEnv = process.env) {
  const url = new URL(env.XENIX_TEST_DATABASE_URL ?? 'postgres://xenix:xenix-dev-only@127.0.0.1:55492/xenix_credits')
  if (!['postgres:', 'postgresql:'].includes(url.protocol) || !['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname)
    || url.search || url.hash) throw new Error('XENIX_TEST_DATABASE_URL must select a local PostgreSQL instance')
  return url
}
