#!/bin/sh
set -eu

: "${APP_NAME:=taoSync}"
: "${OPENWRT_ARCH:?Missing OPENWRT_ARCH}"

apk add --no-cache patchelf
python -m pip install --no-cache-dir -r requirements.txt "tzdata==2026.3"

ld_musl=$(ls /lib/ld-musl-*.so.1 | head -n 1)
test -n "$ld_musl"
ld_musl_name=$(basename "$ld_musl")

bootloader=$(python - <<'PY'
import pathlib
import PyInstaller

root = pathlib.Path(PyInstaller.__file__).parent / 'bootloader'
cand = root / PyInstaller.PLATFORM / 'run'
matches = [cand] if cand.is_file() else sorted(root.glob('Linux-*/run'))
if len(matches) != 1:
    raise SystemExit(f'Unexpected bootloaders for {PyInstaller.PLATFORM}: {matches}')
print(matches[0])
PY
)

patchelf --set-interpreter "/usr/lib/taosync/_internal/${ld_musl_name}" \
	--set-rpath '$ORIGIN/_internal' "$bootloader"

printf 'openwrt-%s' "$OPENWRT_ARCH" > build-target.txt
trap 'rm -f build-target.txt' EXIT

python -m PyInstaller --noconfirm --clean \
	--distpath "/app/dist/openwrt-${OPENWRT_ARCH}" \
	--workpath "/app/build/openwrt-${OPENWRT_ARCH}" \
	"${APP_NAME}.spec"

internal="/app/dist/openwrt-${OPENWRT_ARCH}/${APP_NAME}/_internal"
cp -L "$ld_musl" "${internal}/${ld_musl_name}"
chmod 755 "${internal}/${ld_musl_name}"

for lib in /usr/lib/libz.so.1 /lib/libz.so.1 /usr/lib/libgcc_s.so.1 /lib/libgcc_s.so.1; do
	if [ -f "$lib" ]; then
		base=$(basename "$lib")
		if [ ! -e "${internal}/${base}" ]; then
			cp -L "$lib" "${internal}/${base}"
			chmod 755 "${internal}/${base}"
		fi
	fi
done

target_bin="/app/dist/openwrt-${OPENWRT_ARCH}/${APP_NAME}/${APP_NAME}"
chmod 755 "$target_bin"
chmod -R a+rX "/app/dist/openwrt-${OPENWRT_ARCH}"

actual_interp=$(patchelf --print-interpreter "$target_bin")
expected_interp="/usr/lib/taosync/_internal/${ld_musl_name}"
if [ "$actual_interp" != "$expected_interp" ]; then
	echo "Unexpected ELF interpreter: got '$actual_interp', expected '$expected_interp'" >&2
	exit 1
fi
echo "Verified OpenWrt ELF interpreter: $actual_interp"
