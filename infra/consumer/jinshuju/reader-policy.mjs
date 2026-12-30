// Only complete snapshots can prove a payment. A quiet recent window can defer a deep scan.
export function recentWindow() {
  const scans = new Map()
  return (form, slice, force, now = Date.now()) => {
    const {entries, count} = slice
    if (entries.length >= count || entries.length < 2) return { skip: false }
    // Don't assume a newest-first sort when a user has rearranged their view.
    if (!entries.every(({serial}, i) => !i || Number(entries[i - 1].serial) > Number(serial))) return { skip: false }
    const head = JSON.stringify([count, entries])
    const previous = scans.get(form)
    if (!force && previous?.head === head && now - previous.at < 180_000) return { skip: true }
    // Commit only after the grid has passed consistency checks.
    return { skip: false, commit: () => scans.set(form, {head, at: now}) }
  }
}

export function restriction(text) {
  if (/访问过于频繁|请求过于频繁|访问频率过高|操作过于频繁|稍后再试.*频繁|Too Many Requests/i.test(text)) return 'RATE_LIMIT'
  if (/安全验证|滑块验证|拖动滑块|人机验证|验证码验证|请完成.*验证|captcha/i.test(text)) return 'CHALLENGE'
  if (/暂无权限|无权访问|没有权限|访问受限|账号已冻结|账户已冻结/.test(text)) return 'ACCESS_DENIED'
}

export function responseBlock(status, resource, url) {
  const {hostname} = new URL(url)
  if (!/^(?:[a-z0-9-]+\.)*jinshuju\.net$/i.test(hostname)) return
  if (status === 429) return 'RATE_LIMIT'
  if (['document','xhr','fetch'].includes(resource)) {
    if (status === 401) return 'LOGIN_REQUIRED'
    if (status === 403) return 'ACCESS_DENIED'
  }
}
