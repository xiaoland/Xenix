$verified = $false
if ($env:OCR_CACHE_HIT -eq "true") {
  pdm run build-knowledge-ocr --verify-output
  $verified = $LASTEXITCODE -eq 0
  if (-not $verified) {
    Remove-Item -LiteralPath "dist/knowledge-ocr" -Recurse -Force -ErrorAction SilentlyContinue
  }
}
if (-not $verified) {
  pdm run build-knowledge-ocr
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
