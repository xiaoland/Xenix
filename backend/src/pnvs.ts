import { ecsCredential, sdkDefault } from './aliyun'
import Client, { SendSmsVerifyCodeRequest } from '@alicloud/dypnsapi20170525'
import { $OpenApiUtil } from '@alicloud/openapi-core'
import type { CodeSender } from './auth-providers'

function ecsClient(roleName: string) {
  const credential = ecsCredential(roleName)
  return new (sdkDefault(Client))(new $OpenApiUtil.Config({
    credential, endpoint: 'dypnsapi.aliyuncs.com', regionId: 'cn-hangzhou',
    connectTimeout: 2500, readTimeout: 5500, disableSdkUserAgentInsights: true,
  }))
}

// Delivery only. The challenge digest, single-use check, expiration and attempt limits
// belong to Xenix. Do not request a second provider-generated code or retry a send.
export function pnvsSms({ roleName, signName, templateCode }: { roleName: string; signName: string; templateCode: string },
  client: Pick<Client, 'sendSmsVerifyCode'> = ecsClient(roleName)): CodeSender {
  return {
    async send({ subject, code, challengeId }) {
      const result = await client.sendSmsVerifyCode(new SendSmsVerifyCodeRequest({
        phoneNumber: subject.slice(3), countryCode: '86', signName, templateCode,
        templateParam: JSON.stringify({ code, min: '5' }), autoRetry: 0, returnVerifyCode: false,
        validTime: 300, interval: 60, outId: challengeId,
      }))
      const { body } = result
      return { result: body?.success && body.code === 'OK' ? 'accepted' : 'unavailable',
        detail: { provider: 'pnvs', status: result.statusCode, code: body?.code, message: body?.message,
          providerRequestId: body?.requestId, bizId: body?.model?.bizId } }
    },
  }
}
