FROM gradle:8.9-jdk17-jammy

USER root
ENV ANDROID_HOME=/opt/android-sdk \
    ANDROID_SDK_ROOT=/opt/android-sdk \
    PATH=/opt/android-sdk/cmdline-tools/latest/bin:/opt/android-sdk/platform-tools:${PATH} \
    GRADLE_USER_HOME=/home/gradle/.gradle

ARG ANDROID_CMDLINE_TOOLS_REVISION=15859902

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p "${ANDROID_HOME}/cmdline-tools/latest" \
    && mkdir -p /home/gradle/.android/licenses \
    && curl -fsSL "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_TOOLS_REVISION}_latest.zip" -o /tmp/android-cli.zip \
    && unzip -q /tmp/android-cli.zip -d /tmp/android-cli \
    && mv /tmp/android-cli/cmdline-tools/* "${ANDROID_HOME}/cmdline-tools/latest/" \
    && rm -rf /tmp/android-cli /tmp/android-cli.zip \
    && ln -s /home/gradle/.android/licenses "${ANDROID_HOME}/licenses" \
    && chown -R gradle:gradle "${ANDROID_HOME}" /home/gradle/.gradle /home/gradle/.android

USER gradle
WORKDIR /workspace
COPY --chown=gradle:gradle docker-build-apk.sh /usr/local/bin/docker-build-apk
ENTRYPOINT ["bash", "/usr/local/bin/docker-build-apk"]
