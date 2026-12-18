#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
SX_SWIFT_BINARY="$(xcrun --find swiftc)"
SX_TEST_MACRO="${SX_SWIFT_BINARY:h}/../lib/swift/host/plugins/testing/libTestingMacros.dylib"
if [[ -f "$SX_TEST_MACRO" ]]; then
  swift test --package-path ShengXuCore -Xswiftc -load-plugin-library -Xswiftc "$SX_TEST_MACRO" "$@"
else
  swift test --package-path ShengXuCore "$@"
fi
