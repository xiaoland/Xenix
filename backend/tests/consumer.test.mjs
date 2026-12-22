import { test } from 'node:test'
import { finish, reserve } from '../dist/test-support.js'
import { commerceTests } from './commerce.mjs'
import { consumerFixture } from './consumer-fixture.mjs'
import { legacyMigration, deliveryAndInvitations, wechatCallback, identityAndSessions, revocationDuringAdmission } from './consumer-auth.mjs'
import { modelRequests, interruptedStreams, walletSettlement } from './consumer-ai.mjs'
import { legacyStripe, stripeOrders } from './consumer-stripe.mjs'
import { productionContracts, runtimeRecovery } from './consumer-runtime.mjs'

test('消费后端通过隔离 PostgreSQL、真实 HTTP 与本地上游验收', { timeout: 150_000 }, async (t) => {
  const fixture = await consumerFixture(t)
  await t.test('0000 迁移保留历史、吊销旧会话，认领须双重证明', () => legacyMigration(fixture))
  await t.test('邮箱与短信验证码、邀请策略、重发、失败及尝试上限', () => deliveryAndInvitations(fixture))
  await t.test('微信领取凭据、回调单次消费、拒绝、取消与 provider 故障', () => wechatCallback(fixture))
  await t.test('身份绑定与解绑、二次验证用途及三类会话撤销', () => identityAndSessions(fixture))
  await t.test('请求已鉴权但仍在等待账号锁时撤销会话，不产生预占', () => revocationDuringAdmission(fixture))
  await t.test('模型 JSON、工具流、请求去重、用量、积分流水及内容隔离', () => modelRequests(fixture))
  await t.test('流中断后有证据结算，缺用量、超预算和失败释放', () => interruptedStreams(fixture))
  await t.test('并发预占、按最早到期扣款、预占跨到期、重试与恢复', () => walletSettlement(fixture))
  await t.test('Stripe 结账与门户可用，签名和旧流水去重接入新钱包', () => legacyStripe(fixture))
  const restart = await commerceTests(t, { ...fixture, commerce: fixture.application.commerce, reserve, finish })
  await t.test('Stripe SDK 对本地回环替身执行统一支付、关单、退款和账单操作', () => stripeOrders(fixture))
  await t.test('生产双重禁用和样例覆盖', () => productionContracts(fixture))
  await t.test('构建入口启动后自动恢复超期预占并清理过期会话', () => runtimeRecovery(fixture, restart))
})
