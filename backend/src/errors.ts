import type { ErrorCode } from '../contract'

export class BusinessError extends Error {
  constructor(readonly code: ErrorCode) { super(code) }
}
