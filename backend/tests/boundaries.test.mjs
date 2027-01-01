import assert from 'node:assert/strict'
import test from 'node:test'
import ts from 'typescript'

test('HTTP 路由通过业务服务访问数据，不直接依赖数据库或 ORM', () => {
  const { config } = ts.readConfigFile('tsconfig.json', ts.sys.readFile)
  const { fileNames, options } = ts.parseJsonConfigFileContent(config, ts.sys, '.')
  const program = ts.createProgram(fileNames, options)
  const checker = program.getTypeChecker()
  for (const file of fileNames.filter(name => name.startsWith('src/'))) {
    const source = program.getSourceFile(file)
    const imports = source.statements.filter(ts.isImportDeclaration).map(node => node.moduleSpecifier.text)
    if (!imports.includes('hono')) continue
    for (const name of imports) {
      assert.doesNotMatch(name, /^(?:drizzle-orm|pg)(?:\/|$)|^(?:\.\.?\/)+(?:db|schema)(?:\.js)?$/, file + ' imports ' + name)
    }
    // An injected service can expose its database without importing it in this file.
    function visit(node) {
      if (ts.isCallExpression(node)) {
        const declaration = checker.getResolvedSignature(node)?.declaration
        const origin = declaration?.getSourceFile().fileName
        if (origin && /\/node_modules\/(drizzle-orm|@types\/pg)\//.test(origin)) {
          const { line } = source.getLineAndCharacterOfPosition(node.getStart())
          assert.fail(`${file}:${line + 1} 请把 ${node.expression.getText()} 移入业务服务或数据访问层`)
        }
      }
      ts.forEachChild(node, visit)
    }
    visit(source)
  }
})
