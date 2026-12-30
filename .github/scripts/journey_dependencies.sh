#!/usr/bin/env bash
set -euo pipefail
packages=(nginx-light postgresql-client libegl1 libopengl0 libxcb-cursor0 libxkbcommon-x11-0 libpulse0 fonts-noto-cjk)
apt_options=(-o Acquire::Retries=2 -o Acquire::https::Timeout=20 -o Acquire::http::Timeout=20)
sudo apt-get "${apt_options[@]}" update -qq
sudo apt-get "${apt_options[@]}" install -y -qq "${packages[@]}"
