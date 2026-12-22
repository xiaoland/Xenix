#!/bin/bash
# Runs only in the protected macOS release job on a disposable runner.
set -euo pipefail
umask 077
private=$(mktemp -d)
keychain="$private/release.keychain-db"
cleanup() {
    security delete-keychain "$keychain" >/dev/null 2>&1 || true
    rm -rf "$private"
}
trap cleanup EXIT
: "${XENIX_MAC_SIGN_IDENTITY:?}" "${MAC_CERT_PASSWORD:?}" "${MAC_CERT_P12_BASE64:?}"
: "${MAC_NOTARY_KEY_BASE64:?}" "${MAC_NOTARY_KEY_ID:?}" "${MAC_NOTARY_ISSUER:?}"
password=$(openssl rand -hex 32)
printf '%s' "$MAC_CERT_P12_BASE64" | base64 -D > "$private/identity.p12"
printf '%s' "$MAC_NOTARY_KEY_BASE64" | base64 -D > "$private/notary.p8"
security create-keychain -p "$password" "$keychain"
security set-keychain-settings -lut 14400 "$keychain"
security unlock-keychain -p "$password" "$keychain"
security import "$private/identity.p12" -k "$keychain" -P "$MAC_CERT_PASSWORD" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$keychain" >/dev/null
security list-keychains -d user -s "$keychain" login.keychain-db
security find-identity -v -p codesigning "$keychain" | grep -F "\"$XENIX_MAC_SIGN_IDENTITY\""
export XENIX_NOTARY_PROFILE=xenix-macos-release
xcrun notarytool store-credentials "$XENIX_NOTARY_PROFILE" --key "$private/notary.p8" \
    --key-id "$MAC_NOTARY_KEY_ID" --issuer "$MAC_NOTARY_ISSUER" --keychain "$keychain"
export XENIX_NOTARY_KEYCHAIN="$keychain"
unset MAC_CERT_PASSWORD MAC_CERT_P12_BASE64 MAC_NOTARY_KEY_BASE64 MAC_NOTARY_KEY_ID MAC_NOTARY_ISSUER
rm -f "$private/identity.p12" "$private/notary.p8"
.venv/bin/python scripts/package_app.py --edition "$1"
.venv/bin/python scripts/package_dmg.py "dist/macos-$(uname -m)/$2.app"
