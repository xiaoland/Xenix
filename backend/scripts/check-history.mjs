import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { deepStrictEqual, match } from 'node:assert/strict'

const base = process.argv[2]
match(base, /^[0-9a-f]{40}$/)
const old = path => execFileSync('git', ['show', base + ':backend/drizzle/' + path])
const read = path => readFileSync(new URL('../drizzle/' + path, import.meta.url))
const journal = 'meta/_journal.json'
const prior = JSON.parse(old(journal))
const current = JSON.parse(read(journal))
deepStrictEqual({ ...current, entries: current.entries.slice(0, prior.entries.length) }, prior)
for (const { tag } of prior.entries) {
  for (const file of [tag + '.sql', 'meta/' + tag.slice(0, 4) + '_snapshot.json']) {
    deepStrictEqual(old(file).equals(read(file)), true, 'Applied migration changed: ' + file)
  }
}
