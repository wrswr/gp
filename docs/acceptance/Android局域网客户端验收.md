# Android 局域网客户端验收

## 交付范围

- Android Kotlin WebView 客户端位于 `mobile-android/`。
- APK 连接电脑运行的 Lumo Trade Web 服务，不在手机本地运行研判后端。
- 用户可首次填写服务器地址，并在应用顶栏切换地址；最近使用地址保存在应用偏好设置。
- Docker 默认仅绑定 `127.0.0.1`。`start_server_for_apk.bat` 显式启用局域网监听。

## 验收步骤

1. 确认 Docker Desktop 正在运行。
2. 在项目根目录执行 `docker compose -f compose.android.yaml run --build --rm android-builder`；首次运行时由使用者阅读并接受 Android SDK license。
3. 确认 APK 出现在 `mobile-android/app/build/outputs/apk/debug/app-debug.apk`。
4. APK 安装到 Android 手机；局域网模式下，手机和电脑连接同一 Wi-Fi。
5. 局域网模式运行 `start_server_for_apk.bat`，在手机输入电脑 Wi-Fi IPv4 地址和端口 `7070`。
6. 确认首页可加载、研判请求可提交、服务器关闭时可显示连接失败并可重试。
7. 在应用中切换服务器地址，确认新地址生效；重启 APK 后确认仍记得最后地址。
8. 检查 Windows 防火墙仅允许受信任的专用网络访问 TCP 7070，路由器没有设置端口转发。
9. 如使用公网隧道，先验证隧道目标指向 7070，并在隧道入口启用 HTTPS、认证和访问限制，再用完整域名连接 APK。

## 当前状态

客户端和 Docker 构建配置已创建。本机 Android 构建工具安装在 `E:\android-build-tools`（Microsoft OpenJDK 17、Gradle 8.9、Android SDK Platform 35、Build Tools 34.0.0）。用户同意后已接受 Android SDK 许可并安装组件。2026-10-18 本机执行 `:app:assembleDebug` 构建成功，APK 位于 `E:\lumo-trade\LumoTrade-Android-debug.apk`，包名 `com.lumo.trade.mobile`，版本 `1.0.0`，大小约 803 KiB；`apksigner verify` 验证通过，使用 Android debug 签名。Natapp 首页 HTTP 已从开发环境验证可达，但当前没有连接 Android 设备，尚未完成设备端安装及完整 API 流程联调。Debug 签名仅适合个人测试；正式发布需使用用户自己的 release keystore。

## 风险边界

电脑端 HTTP 和应用当前没有新增登录认证，局域网服务只应在本人信任的网络中使用。严禁将 7070 映射到公网。需要外网访问时，应先增加 HTTPS、身份认证和授权控制。
用户更新的 Natapp 域名 `http://h4d6d9fa.natappfree.cc/` 从开发环境访问返回 HTTP 200，页面标题为 Lumo Trade 股票分析中枢；HTTPS 握手失败。已确认 HTTP 首页可达，尚未在 Android APK 内验证完整 API 流程。
