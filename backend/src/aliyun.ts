import Credential, { Config as CredentialConfig } from '@alicloud/credentials'

// The SDK distributes CommonJS defaults. The native ESM loader wraps those one level deeper.
export function sdkDefault<T>(value: T): T {
  return (value as { default?: T }).default ?? value
}

export function ecsCredential(roleName: string) {
  return new (sdkDefault(Credential))(new CredentialConfig({
    type: 'ecs_ram_role', roleName, enableIMDSv2: true, disableIMDSv1: true,
  }))
}
