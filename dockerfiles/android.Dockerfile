FROM --platform=linux/amd64 python:3.11-slim-bookworm AS base

ARG P4A_VERSION=2024.01.21
ARG BUILDOZER_VERSION=1.5.0
ARG CYTHON_VERSION=0.29.34

LABEL org.opencontainers.image.source="https://github.com/dr34m-cn/taosync" \
      org.opencontainers.image.description="Pre-warmed Buildozer/p4a Android builder image for TaoSync"

ENV DEBIAN_FRONTEND=noninteractive \
    JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    PATH="/usr/lib/jvm/java-17-openjdk-amd64/bin:${PATH}" \
    ACLOCAL_PATH=/usr/share/aclocal \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONWARNINGS="ignore:Unable to find acceptable character detection:UserWarning"

RUN set -eux; \
    mkdir -p /usr/share/man/man1; \
    apt-get update -y; \
    apt-get install -y --no-install-recommends \
      autoconf automake libtool libtool-bin libltdl-dev pkg-config \
      zlib1g-dev libncurses5-dev libncursesw5-dev \
      libffi-dev libssl-dev libsqlite3-dev libbz2-dev libreadline-dev liblzma-dev \
      libportaudio2 libportaudiocpp0 \
      ccache git wget curl unzip zip patch rsync ca-certificates \
      perl bzip2 xz-utils file \
      openjdk-17-jdk-headless build-essential; \
    rm -rf /var/lib/apt/lists/*; \
    ln -sf "$(which python3)" /usr/bin/python; \
    python -m pip install --no-cache-dir --upgrade pip; \
    python -m pip install --no-cache-dir \
      "buildozer==${BUILDOZER_VERSION}" \
      "python-for-android==${P4A_VERSION}" \
      "Cython==${CYTHON_VERSION}" \
      virtualenv; \
    python -c "import pythonforandroid; print('p4a version:', pythonforandroid.__version__)"

RUN set -eux; \
    groupadd -g 1001 builder; \
    useradd -m -u 1001 -g 1001 -s /bin/bash builder; \
    mkdir -p /home/builder/app /home/builder/.buildozer /home/builder/.gradle /home/builder/.android; \
    chown -R builder:builder /home/builder

USER builder
WORKDIR /home/builder/app

ENV HOME=/home/builder \
    ANDROID_USER_HOME=/home/builder/.android \
    GRADLE_USER_HOME=/home/builder/.gradle

FROM base AS warmup

COPY --chown=builder:builder buildozer.spec logo.png logo_foreground.png logo_background.png ./
COPY --chown=builder:builder android_src ./android_src

RUN set -eux; \
    mkdir -p front locales common controller mapper service apiServer doc; \
    printf 'print("taosync warmup")\n' > main.py; \
    printf '<html></html>\n' > front/index.html; \
    printf 'app: warmup\n' > locales/zh_CN.yaml; \
    printf '[tao]\n' > doc/config.ini; \
    printf '0.0.0\n' > version.txt; \
    touch apiServer/__init__.py apiServer/trust_manifest.py; \
    sed -i "/^android\.numeric_version[[:space:]]*=/d" buildozer.spec; \
    sed -i "/^version[[:space:]]*=/a android.numeric_version = 100" buildozer.spec; \
    buildozer -v android debug; \
    test -n "$(find bin -maxdepth 1 -name '*.apk' -print -quit)"; \
    for gradlew in .buildozer/android/platform/build-*/dists/*/gradlew; do \
      if [ -x "$gradlew" ]; then \
        (cd "$(dirname "$gradlew")" && ./gradlew --stop) || true; \
      fi; \
    done; \
    rm -rf \
      bin \
      .python-for-android \
      .buildozer/android/app \
      .buildozer/state.db \
      .buildozer/android/platform/build-*/dists/*/build/outputs \
      .buildozer/android/platform/build-*/dists/*/src/main/assets/private.tar \
      .buildozer/android/platform/build-*/dists/*/src/main/java/com/github/taosync \
      /home/builder/.gradle/daemon \
      /home/builder/.android/debug.keystore* \
      /home/builder/.cache/pip; \
    find /home/builder/.buildozer/android/platform -maxdepth 1 -name '*.zip' -delete

FROM base AS final

COPY --from=warmup --chown=builder:builder /home/builder/.buildozer /home/builder/.buildozer
COPY --from=warmup --chown=builder:builder /home/builder/.gradle /home/builder/.gradle
COPY --from=warmup --chown=builder:builder /home/builder/app/.buildozer /home/builder/app/.buildozer
