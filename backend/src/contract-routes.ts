import type { Context, Hono } from 'hono'
import { z } from 'zod'
import { endpoints } from '../contract'
import { fail, jsonInput, validate, type Env } from './http'

type Key = Extract<keyof typeof endpoints,
  `${string} /v1/admin/${string}` | `${string} /v1/orders${string}` | 'GET /v1/catalog' | 'POST /__dev/payments/wechat'>
type Spec<K extends Key> = (typeof endpoints)[K]
type Part<K extends Key, P extends string> = Spec<K> extends Record<P, infer S extends z.ZodType> ? z.output<S> : undefined
type RequestData<K extends Key> = { [P in 'headers' | 'params' | 'query' | 'body']: Part<K, P> }
type Result<K extends Key> = z.output<Spec<K>['responses'][keyof Spec<K>['responses']]>
type JsonSpec = {
  headers?: z.ZodType; params?: z.ZodType; query?: z.ZodType; body?: z.ZodType
  responses: { 200?: z.ZodType; 204?: z.ZodType }
}

// The endpoint key supplies the Hono path, input/output types and the runtime codecs together.
export function bind<K extends Key>(app: Hono<Env>, key: K, handler: (
  input: RequestData<K>, context: Context<Env>,
) => Promise<Result<K>>) {
  const schema: JsonSpec = endpoints[key]
  const [method, path] = key.split(' ')
  app.on(method!, path!.replace(/\{(\w+)\}/g, ':$1'), async (c) => {
    const params = schema.params && validate(c, schema.params, c.req.param())
    if (params && !params.success) return fail(c, key.includes('/catalog/products/') ? 'invalid_request' : 'not_found')
    const headers = schema.headers && validate(c, schema.headers, c.req.header())
    if (headers && !headers.success) return fail(c, 'invalid_request')
    const query = schema.query && validate(c, schema.query, c.req.query())
    if (query && !query.success) return fail(c, 'invalid_cursor')
    const raw = schema.body ? await jsonInput(c) : undefined
    const data = schema.body && validate(c, schema.body, raw)
    if (data && !data.success) {
      const channel = key === 'POST /v1/orders' && z.object({ channel: z.string().min(1) }).safeParse(raw).success
        && data.error.issues.some((i) => i.path[0] === 'channel')
      return fail(c, channel ? 'channel_unavailable' : 'invalid_request')
    }
    const input = { params: params?.data, headers: headers?.data, query: query?.data, body: data?.data }
    const output = await handler(input as RequestData<K>, c)
    if (output === null && schema.responses[204]) return c.body(null, 204)
    return c.json(schema.responses[200]!.parse(output) as object, 200)
  })
}
