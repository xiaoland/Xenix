// The desktop consumer surface excludes operator commands, webhooks and development controls.
import { z } from 'zod'
import * as contract from '../contract/index.ts'

const operations = {
  'POST /v1/response-events': 'record_response_event',
  'POST /v1/auth/challenges': 'create_challenge',
  'POST /v1/auth/challenges/{id}/verify': 'verify_challenge',
  'GET /v1/me': 'get_me',
  'GET /v1/me/identities': 'list_identities',
  'DELETE /v1/me/identities/{id}': 'unlink_identity',
  'GET /v1/auth/sessions': 'list_sessions',
  'DELETE /v1/auth/session': 'sign_out',
  'DELETE /v1/auth/sessions/{id}': 'revoke_session',
  'DELETE /v1/auth/sessions': 'revoke_all_sessions',
  'GET /v1/wallet': 'get_wallet',
  'GET /v1/wallet/entries': 'list_entries',
  'GET /v1/usage': 'list_usage',
  'GET /v1/usage/conversations/{id}': 'get_conversation_usage',
  'GET /v1/catalog': 'get_catalog',
  'POST /v1/orders': 'create_order',
  'GET /v1/orders': 'list_orders',
  'GET /v1/orders/{id}': 'get_order',
  'POST /v1/orders/{id}/close': 'close_order',
  'GET /v1/ai/requests/{requestId}': 'get_ai_request',
  'POST /v1/embeddings': 'embeddings',
  'POST /v1/chat/completions': 'chat_completions',
}

const registries = { input: z.registry(), output: z.registry() }
const paths = {}
function schema(value, io) {
  const { $schema, ...result } = z.toJSONSchema(value, { io })
  return result
}
function reference(value, io = 'output') {
  const entry = Object.entries(contract).find(([, exported]) => value === exported)
  if (!entry) throw new Error('Export the schema for each client request and response by name')
  const name = entry[0][0].toUpperCase() + entry[0].slice(1)
  if (!registries[io].has(value)) registries[io].add(value, { id: name })
  return { $ref: '#/components/schemas/' + name }
}
function json(value, io) {
  return { 'application/json': { schema: reference(value, io) } }
}

for (const [key, operationId] of Object.entries(operations)) {
  const [method, path] = key.split(' ')
  const endpoint = contract.endpoints[key]
  if (!endpoint) throw new Error('Unknown desktop operation ' + key)
  const parameters = []
  const responses = {}
  const operation = { operationId, parameters, responses }
  for (const [field, location] of [['params', 'path'], ['query', 'query'], ['headers', 'header']]) {
    if (!endpoint[field]) continue
    const shape = schema(endpoint[field], 'input')
    for (const [name, value] of Object.entries(shape.properties)) {
      const required = shape.required?.includes(name) ?? false
      if (name === 'authorization') {
        operation.security = [{ bearer: [] }]
        if (!required) operation.security.push({})
      } else {
        parameters.push({ name, in: location, required, schema: value })
      }
    }
  }
  if (endpoint.body) operation.requestBody = { required: true, content: json(endpoint.body, 'input') }
  for (const [status, body] of Object.entries(endpoint.responses)) {
    const response = responses[status] = { description: 'Success' }
    if (status === '204') continue
    if (operationId === 'chat_completions') {
      response.content = json(contract.chatResponse)
      response.content['text/event-stream'] = {
        schema: { type: 'string' }, 'x-event-schema': reference(contract.streamEvent),
      }
    } else response.content = json(body)
  }
  for (const code of endpoint.errors) {
    const response = responses[contract.problems[code].status] ??= {
      description: 'Consumer API problem',
      content: { 'application/problem+json': { schema: reference(contract.errorResponse) } },
      'x-problem-types': [],
    }
    response['x-problem-types'].push(contract.problemType(code))
  }
  const tracksRequest = parameters.some(p => p.name === 'x-request-id' || p.name === 'requestId')
  for (const [status, response] of Object.entries(responses)) {
    if (tracksRequest) {
      response.headers = {
        'X-Request-ID': { required: status === '200', schema: schema(contract.requestId, 'output') },
      }
    }
    if (response['x-problem-types']?.includes(contract.problemType('rate_limited'))) {
      response.headers ??= {}
      response.headers['Retry-After'] = { required: true, schema: { type: 'integer', minimum: 1 } }
    }
  }
  const methods = paths[path] ??= {}
  methods[method.toLowerCase()] = operation
}

// Give nested resources one stable name wherever they appear, including paged lists.
for (const shared of [contract.quoteResponse, contract.identityResponse, contract.modelUsage, contract.chatChunk]) {
  reference(shared)
}
for (const scope of contract.reauthScope.options) {
  if (!(scope.shape.action instanceof z.ZodLiteral)) continue
  const name = scope.shape.action.value.split('_').map(word => word[0].toUpperCase() + word.slice(1)).join('')
  registries.input.add(scope, { id: name + 'Request' })
}
registries.output.add(contract.entriesResponse.shape.items.element, { id: 'WalletEntry' })
registries.output.add(contract.meResponse.shape.id, { id: 'ResourceId' })
registries.output.add(contract.challengeResponse.shape.expiresAt, { id: 'Timestamp' })
registries.output.add(contract.meResponse.shape.credits, { id: 'Units' })
const schemas = {}
for (const [io, registry] of Object.entries(registries)) {
  const doc = z.toJSONSchema(registry, { io, uri: (name) => '#/components/schemas/' + name })
  for (const [name, { $schema, $id, ...model }] of Object.entries(doc.schemas)) schemas[name] = model
}

console.log(JSON.stringify({
  openapi: '3.1.0', info: { title: 'Xenix desktop API', version: '1' }, paths,
  components: { schemas, securitySchemes: { bearer: { type: 'http', scheme: 'bearer' } } },
}, null, 2))
