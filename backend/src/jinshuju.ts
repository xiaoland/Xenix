import type { Config } from './config'

// Free-plan x_field_1 is editable. Use it for matching only, never as proof of payment.
export function jinshujuStore(config: Config) {
  const { JINSHUJU_FORM: form, JINSHUJU_MERCHANT: merchant, JINSHUJU_QUOTE_ID: quoteId } = config
  if (!form || !merchant || !quoteId) return
  return { channel: 'jinshuju' as const, merchant, form, quoteId, accepting: config.JINSHUJU_ACCEPT_NEW === 'true' }
}

export type JinshujuStore = NonNullable<ReturnType<typeof jinshujuStore>>

export function formLink(form: string, orderId: string) {
  const url = new URL('https://jinshuju.net/f/' + form)
  url.searchParams.set('x_field_1', orderId.replaceAll('-', ''))
  return { type: 'qr' as const, codeUrl: url.href }
}
