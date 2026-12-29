import { readFileSync, readdirSync } from 'node:fs'
import { posix } from 'node:path'
import ts from 'typescript'

// Check source imports as well as the separate esbuild check of release inputs.
// A type-only edge can't introduce a runtime cycle. Hono's JWT helpers are not routes.
function describe(file, source) {
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest)
  const dependencies = new Set()
  let route = false
  let persistence = false
  function visit(node) {
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
      const specifier = node.moduleSpecifier
      if (!specifier || !ts.isStringLiteral(specifier)) return
      const name = specifier.text
      if (name === 'hono' || name === '@hono/node-server') route = true
      if (['drizzle-orm', 'pg', './schema'].includes(name)) persistence = true
      if (!name.startsWith('.') || node.isTypeOnly || node.importClause?.isTypeOnly) return
      const bindings = node.importClause?.namedBindings
      if (!node.importClause?.name && bindings && ts.isNamedImports(bindings)
        && bindings.elements.every(item => item.isTypeOnly)) return
      dependencies.add(posix.join(posix.dirname(file), name).replace(/\.[jt]s$/, ''))
    }
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)
      && ['transaction', 'select', 'selectDistinctOn'].includes(node.expression.name.text)) {
      persistence = true
    }
    ts.forEachChild(node, visit)
  }
  visit(ast)
  return { dependencies, route, persistence }
}

export function checkBoundaries(sources) {
  const modules = new Map(Object.entries(sources).map(([file, source]) => [file, describe(file, source)]))
  const visited = new Set()
  function check(file, path) {
    if (path.includes(file)) throw Error('Runtime import cycle: ' + [...path, file].join(' -> '))
    if (visited.has(file)) return
    visited.add(file)
    const unit = modules.get(file)
    if (unit.route && unit.persistence) throw Error(file + ': move database access out of the HTTP handler')
    for (const name of unit.dependencies) {
      const target = modules.get(name)
      if (!target) continue
      if (!unit.route && target.route) throw Error(file + ': cannot depend on HTTP module ' + name)
      if (file.endsWith('-store') && name.endsWith('-service')) throw Error(file + ': cannot depend on ' + name)
      check(name, [...path, file])
    }
  }
  for (const file of modules.keys()) check(file, [])
}

export function checkSources() {
  const files = readdirSync('src', { recursive: true }).filter(file => file.endsWith('.ts'))
  checkBoundaries(Object.fromEntries(files.map(file => [
    file.replaceAll('\\', '/').slice(0, -3), readFileSync('src/' + file, 'utf8'),
  ])))
}
