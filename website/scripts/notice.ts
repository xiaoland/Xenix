export function previewNotice(rehearsal = false) {
  return rehearsal
    ? '<aside class="preview-notice"><strong>内部预览</strong><span>付款会实际扣款，积分不会自动转入正式版。</span></aside>'
    : "";
}
