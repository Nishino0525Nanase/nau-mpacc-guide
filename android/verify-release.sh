#!/usr/bin/env bash
# Test the published installers without a build or access to the signing key.
set -euo pipefail
out=android/artifacts/smoke
mkdir -p "$out"
sdk="${ANDROID_HOME:?Missing Android SDK}"
tmp=$(mktemp -d "${RUNNER_TEMP:-/tmp}/guide-avd.XXXXXXXX")
export ANDROID_USER_HOME="$tmp/user" ANDROID_EMULATOR_HOME="$tmp/user" ANDROID_AVD_HOME="$tmp/user/avd"
export ANDROID_SDK_ROOT="$sdk"
export PATH="$sdk/platform-tools:$PATH"
unset ANDROID_SDK_HOME
mkdir -p "$ANDROID_AVD_HOME"
prior=previous/dist/downloads/nau-mpacc-guide-1.0.6.apk
current=dist/downloads/nau-mpacc-guide-1.0.7.apk
echo "29c4519a3f52aea19a142b5efa823c98f54e9e47f6f4e58b324baffe4570015d  $prior" | sha256sum -c -
echo "31ad1fd3ead666b900382a32ff43e9babcf48bb94e47d32f58cc605714f09784  $current" | sha256sum -c -
sha256sum "$prior" "$current" > "$out/installers.sha256"
# Use a known emulator with its own graphics stack instead of the host's default.
curl --retry 3 -fsSL 'https://dl.google.com/android/repository/emulator-linux_x64-13025442.zip' -o "$tmp/emulator.zip"
echo "7b8c1d3173d825cda94933e4b8c0e562cd9f470c46e09ddcc87ee0f9b894c13b  $tmp/emulator.zip" | sha256sum -c -
unzip -qo "$tmp/emulator.zip" -d "$tmp"
cp "$tmp/emulator/source.properties" "$out/emulator-version.txt"
image='system-images;android-34;google_apis;x86_64'
"$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' 'build-tools;35.0.0' "$image" > "$tmp/sdk.log"
for apk in "$prior" "$current"; do
  "$sdk/build-tools/35.0.0/apksigner" verify --print-certs "$apk" |
    grep -Fx 'Signer #1 certificate SHA-256 digest: 5ccc0ee83c6b431026e864fa1d15b962a0e4f5e948a43930eb5939aa473d5d29' >> "$out/signatures.txt"
done
echo no | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd --name guide --package "$image" --device pixel_6 --force
sudo chown "$(id -u)" /dev/kvm
# Render with Mesa's software OpenGL in a local virtual display.
sed -i -E 's/^hw.lcd.width *=.*/hw.lcd.width=720/;s/^hw.lcd.height *=.*/hw.lcd.height=1600/;s/^hw.lcd.density *=.*/hw.lcd.density=280/' "$ANDROID_AVD_HOME/guide.avd/config.ini"
export LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe DISPLAY=:98
Xvfb "$DISPLAY" -screen 0 1024x768x24 -nolisten tcp > "$tmp/display.log" 2>&1 &
display=$!
adb start-server
"$tmp/emulator/emulator" -avd guide -accel on -no-window -no-boot-anim -no-snapshot -no-audio \
  -gpu host -feature -Vulkan -camera-back none -camera-front none \
  -cores 2 -memory 3584 > "$tmp/emulator.log" 2>&1 &
emu=$!
cleanup() {
  status=$?
  set +e
  if ((status)); then
    grep -Ei 'emulator version|FATAL|^ERROR|^PANIC|boot completed|renderer|failed to initialize|opengl|segmentation|crash|address space' "$tmp/emulator.log" | head -50 > "$out/emulator-diagnostic.txt"
    timeout 8s adb logcat -d -b crash -t 50 > "$out/crash.txt"
  fi
  timeout 6s adb emu kill >/dev/null 2>&1
  kill "$emu" "$display" 2>/dev/null
  exit "$status"
}
trap cleanup EXIT
timeout 120s adb wait-for-device
for i in {1..100}; do
  kill -0 "$emu"
  if [[ "$(timeout 5s adb shell getprop sys.boot_completed | tr -d '\r')" == 1 ]]; then break; fi
  sleep 2
done
test "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1
test "$(adb shell getprop ro.build.version.sdk | tr -d '\r')" = 34
adb shell getprop ro.build.fingerprint > "$out/platform.txt"
adb shell input keyevent 82
for key in window_animation_scale transition_animation_scale animator_duration_scale; do
  adb shell settings put global "$key" 0
done
adb shell settings put system screen_off_timeout 1800000
adb shell svc power stayon true
adb shell wm density 280
adb shell wm size > "$out/resolution.txt"
# No requests from the app to the live guide or its analytics collector.
adb shell svc wifi disable
adb shell svc data disable
adb shell cmd connectivity airplane-mode enable
adb shell settings put global http_proxy 127.0.0.1:1
test "$(adb shell settings get global airplane_mode_on | tr -d '\r')" = 1
test "$(adb shell settings get global http_proxy | tr -d '\r')" = '127.0.0.1:1'
echo 'airplane_mode_on=1 http_proxy=127.0.0.1:1' > "$out/network.txt"
package=cn.nau.mpacc.guide
version() {
  adb shell dumpsys package "$package" | grep -E '^[[:space:]]*(versionCode|versionName)=' | tr -d '\r' | tee "$out/version-$1.txt"
  grep -q "versionName=1.0.$1" "$out/version-$1.txt"
  grep -q "versionCode=$((1+$1)) " "$out/version-$1.txt"
}
timeout 60s adb install "$prior"
version 6
timeout 60s adb install -r "$current"
version 7
echo 'PASS: 1.0.6 installed, in-place upgrade to 1.0.7' | tee "$out/upgrade.txt"
adb logcat -c
adb logcat -b crash -v brief > "$out/android-crash-buffer.txt" 2>&1 &
export EMU_PID="$emu"
status=0
for group in core extra contacts documents; do
  kill -0 "$emu"
  echo "::group::Release interaction checks ($group)"
  timeout 320s python3 -u android/release-interactions.py "$group" || status=1
  echo "::endgroup::"
done
exit "$status"
