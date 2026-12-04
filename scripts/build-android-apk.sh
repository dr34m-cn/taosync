#!/usr/bin/env bash
set -euo pipefail

: "${APP_NAME:?Missing APP_NAME}"
: "${VERSION:?Missing VERSION}"
: "${BUILDOZER_SPEC:=buildozer.spec}"

SRC_DIR="${ANDROID_SRC_DIR:-/src}"
OUT_DIR="${ANDROID_OUT_DIR:-/out}"
WORK_DIR="/home/builder/app"

cd "$WORK_DIR"

# Sync fresh repository files (including built frontend in front/) while
# preserving the pre-warmed .buildozer/ native recipes and dists inside the image.
rsync -rlpt --no-owner --no-group --chmod=u+w --delete \
  --exclude='.git/' \
  --exclude='web/' \
  --exclude='.buildozer/' \
  --exclude='bin/' \
  --exclude='.python-for-android/' \
  "${SRC_DIR}/" "${WORK_DIR}/"

test -f front/index.html
test -f locales/zh_CN.yaml
test -f "$BUILDOZER_SPEC"
test -f main_android.py

# Clean per-run outputs and project-local state.db so buildozer always applies
# current buildozer.spec settings and fresh android_src/ while reusing native builds.
rm -rf \
  bin \
  .python-for-android \
  .buildozer/android/app \
  .buildozer/state.db \
  .buildozer/android/platform/build-*/dists/*/build/outputs \
  .buildozer/android/platform/build-*/dists/*/src/main/java/com/github/taosync

cp main_android.py main.py

ver_num="${VERSION#v}"
sed -i "s/^version = .*/version = $ver_num/" "$BUILDOZER_SPEC"
IFS='.' read -r major minor patch <<< "$ver_num"
major="${major%%[!0-9]*}"; major="${major:-0}"
minor="${minor%%[!0-9]*}"; minor="${minor:-0}"
patch="${patch%%[!0-9]*}"; patch="${patch:-0}"
numeric_version=$(( major*10000 + minor*100 + patch ))
# android.numeric_version 必须位于 [app] 段，buildozer 才会传 --numeric-version 给 p4a；
# 否则 p4a 会按 --version 拆分计算 versionCode，遇到 pre-release 后缀(如 3-pre-build0)
# 触发 int() 失败。先删除任意位置的旧行，再紧随 [app] 段的 version 行之后插入。
sed -i "/^android\.numeric_version[[:space:]]*=/d" "$BUILDOZER_SPEC"
sed -i "/^version[[:space:]]*=/a android.numeric_version = $numeric_version" "$BUILDOZER_SPEC"
grep -E "^(version|android\.numeric_version)" "$BUILDOZER_SPEC"

# 显式导出 ANDROID_USER_HOME 并移除 XDG_CONFIG_HOME，强制 AGP 8.1.1 读取固定 keystore。
export ANDROID_USER_HOME="/home/builder/.android"
unset XDG_CONFIG_HOME
mkdir -p "$ANDROID_USER_HOME"
keystore_path="${ANDROID_USER_HOME}/debug.keystore"
cleanup() {
  rm -f "$keystore_path" "${HOME}/.config/.android/debug.keystore"
}
trap cleanup EXIT

expected_sha256=""
if [ -n "${ANDROID_DEBUG_KEYSTORE_BASE64:-}" ]; then
  printf '%s' "$ANDROID_DEBUG_KEYSTORE_BASE64" | tr -d '[:space:]' | base64 -d > "$keystore_path"
  chmod 600 "$keystore_path"
  LC_ALL=C keytool -certreq -keystore "$keystore_path" -alias androiddebugkey -storepass android -keypass android >/dev/null
  expected_sha256=$(LC_ALL=C keytool -list -v -keystore "$keystore_path" -alias androiddebugkey -storepass android \
    | sed -n 's/^[[:space:]]*SHA256:[[:space:]]*//p' | head -n 1)
  if [ -z "$expected_sha256" ]; then
    echo "::error::无法从 ANDROID_DEBUG_KEYSTORE_BASE64 读取 androiddebugkey 证书指纹"
    exit 1
  fi
  echo "已载入固定 Android Debug 签名密钥: $keystore_path (SHA256: $expected_sha256)"
elif [[ "$VERSION" != *dev* ]]; then
  echo "::error::缺少 ANDROID_DEBUG_KEYSTORE_BASE64 Secret，正式/预发布版本禁止使用临时随机密钥签名"
  exit 1
else
  echo "::warning::未配置 ANDROID_DEBUG_KEYSTORE_BASE64，dev 构建将使用临时随机 debug.keystore，无法覆盖升级已安装版本"
fi

PYTHONWARNINGS="ignore:Unable to find acceptable character detection:UserWarning" \
  buildozer -v android debug

apk_path=$(find bin -maxdepth 1 -name '*.apk' -print -quit)
if [ -z "$apk_path" ]; then
  echo "::error::未找到编译产物 APK"
  exit 1
fi

python - "$apk_path" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as zf:
    found = any(
        b'Lcom/github/taosync/ApkInstaller;' in zf.read(name)
        for name in zf.namelist()
        if name.startswith('classes') and name.endswith('.dex')
    )
if not found:
    sys.exit('ApkInstaller class missing from APK DEX')
PY

actual_sha256=$(LC_ALL=C keytool -printcert -jarfile "$apk_path" \
  | sed -n 's/^[[:space:]]*SHA256:[[:space:]]*//p' | head -n 1)
echo "APK 签名证书 SHA256: ${actual_sha256:-unknown}"
if [ -n "$expected_sha256" ]; then
  if [ -z "$actual_sha256" ] || [ "$actual_sha256" != "$expected_sha256" ]; then
    echo "ANDROID_USER_HOME=${ANDROID_USER_HOME:-} XDG_CONFIG_HOME=${XDG_CONFIG_HOME:-}"
    find "$HOME" -maxdepth 3 -name 'debug.keystore' 2>/dev/null || true
    echo "::error::APK 签名证书指纹 (${actual_sha256:-empty}) 与固定密钥 ($expected_sha256) 不一致"
    exit 1
  fi
fi

mkdir -p "$OUT_DIR"
out_apk="${OUT_DIR}/${APP_NAME}-${VERSION}-android-debug.apk"
cp "$apk_path" "$out_apk"
chmod 644 "$out_apk"
echo "Android APK 已生成: $out_apk"
