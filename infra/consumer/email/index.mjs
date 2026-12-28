// Only authenticated backends may submit login challenges. No generic mail relay.
export default {
  async fetch(req, env) {
    if (req.method !== 'POST' || new URL(req.url).pathname !== '/login') return new Response(null, { status: 404 })
    if (!env.SERVICE_KEY || req.headers.get('authorization') !== 'Bearer ' + env.SERVICE_KEY)
      return new Response(null, { status: 403 })
    const input = await req.json().catch(() => null)
    if (!env.SENDER || typeof input?.to !== 'string' || input.to.length > 254
        || !/^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$/.test(input.to)
        || (env.RECIPIENT ? input.to !== env.RECIPIENT : env.DELIVERY !== 'public')
        || typeof input.code !== 'string' || !/^\d{6}$/.test(input.code))
      return new Response(null, { status: 400 })
    try {
      const result = await env.MAIL.send({
        from: env.SENDER, to: input.to,
        subject: 'Xenix 登录验证码',
        text: '你的 Xenix 登录验证码是 ' + input.code + '，5 分钟内有效。请在 Xenix 客户端输入，请勿向他人提供验证码。若非本人操作，请忽略。',
      })
      return new Response(null, { status: result.messageId ? 204 : 502 })
    } catch (error) {
      return new Response(null, { status: error?.code === 'E_RATE_LIMIT_EXCEEDED' ? 429 : 502 })
    }
  },
}
