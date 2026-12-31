#!/bin/sh
# Rebuild the Mac icon from the shared vector mark with librsvg and iconutil.
set -eu
cd "$(dirname "$0")/../src/xenix/resources/logo"
work=$(mktemp -d)
trap 'rm -r "$work"' EXIT
icons="$work/Xenix.iconset"
mkdir "$icons"
for points in 16 32 128 256 512; do
    artwork=on-light.svg
    if [ "$points" -eq 16 ]; then artwork=small/on-light.svg; fi
    mark=$(base64 < "$artwork" | tr -d '\n')
    for scale in 1 2; do
        pixels=$((points * scale))
        suffix=""
        if [ "$scale" = 2 ]; then suffix="@2x"; fi
        # Match the system's 824/1024 tile, with less inset for small icons.
        inset=100
        if [ "$pixels" -le 32 ]; then inset=64; fi
        size=$((1024 - 2 * inset))
        rsvg-convert -w "$pixels" -h "$pixels" -o "$icons/icon_${points}x${points}$suffix.png" <<SVG
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="surface" x2="0" y2="1">
      <stop stop-color="#fff"/>
      <stop offset="1" stop-color="#f2f2f4"/>
    </linearGradient>
  </defs>
  <svg x="$inset" y="$inset" width="$size" height="$size" viewBox="0 0 824 824">
    <rect width="824" height="824" rx="184" fill="url(#surface)"/>
    <image x="40" y="40" width="744" height="744" xlink:href="data:image/svg+xml;base64,$mark"/>
  </svg>
</svg>
SVG
    done
done
iconutil -c icns "$icons" -o Xenix.icns
