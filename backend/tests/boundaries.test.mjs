import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

test('HTTP 路由通过业务服务访问数据，不直接依赖数据库或 ORM', () => {
  for (const file of readdirSync('src', { recursive: true }).filter(path => path.endsWith('.ts'))) {
    const source = ts.createSourceFile(file, readFileSync('src/' + file, 'utf8'), ts.ScriptTarget.Latest)
    const imports = source.statements.filter(ts.isImportDeclaration).map(node => node.moduleSpecifier.text)
    if (!imports.includes('hono')) continue
    for (const name of imports) {
      assert.doesNotMatch(name, /^(?:drizzle-orm|pg)(?:\/|$)|^(?:\.\.?\/)+(?:db|schema)$/, file + ' imports ' + name)
    }
  }
})
