import assert from 'node:assert/strict'
import test from 'node:test'
import { checkBoundaries } from '../scripts/boundaries.mjs'

test('HTTP 依赖方向与运行时循环按 TypeScript 语法检查', () => {
  const route = "import type { Hono } from 'hono'"
  assert.throws(() => checkBoundaries({ route: route + '; db.select()' }), /database access/)
  assert.throws(() => checkBoundaries({ route, wallet: "import './route'" }), /HTTP module/)
  assert.throws(() => checkBoundaries({ a: "export * from './b'", b: "import './a'" }), /cycle/)
  assert.throws(() => checkBoundaries({ 'order-store': "import './order-service'", 'order-service': '' }), /cannot depend/)
  checkBoundaries({ route: route + '; cipher.update(bytes)' })
  checkBoundaries({ a: "import { type B } from './b'", b: "import './a'" })
})
