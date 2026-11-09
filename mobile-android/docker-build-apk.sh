#!/usr/bin/env bash
set -euo pipefail

if [[ ! -f "${ANDROID_HOME}/licenses/android-sdk-license" ]]; then
  echo "首次构建需要你在终端中阅读并接受 Android SDK licenses。"
  sdkmanager --licenses
fi

sdkmanager --install \
  "platform-tools" \
  "platforms;android-35" \
  "build-tools;35.0.0"

exec gradle --no-daemon --stacktrace :app:assembleDebug "$@"
