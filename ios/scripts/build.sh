#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
if [[ -d /Applications/Xcode.app/Contents/Developer ]]; then
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi
if ! xcrun --sdk iphonesimulator --show-sdk-path >/dev/null 2>&1; then
  print -u2 '需要先安裝 Xcode，開啟並完成授權與 iOS 平台元件安裝。'
  exit 1
fi
/usr/bin/base64 --decode < ShengXu/Resources/AppIcon.base64 > ShengXu/Resources/Assets.xcassets/AppIcon.appiconset/AppIcon.png
xcodebuild -project ShengXu.xcodeproj -scheme ShengXu -configuration Debug \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath "${TMPDIR:-/tmp}/ShengXu-iOS-Build" \
  CODE_SIGNING_ALLOWED=NO build
