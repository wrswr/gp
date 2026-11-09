# Android APK：连接电脑上的 Lumo Trade 服务

## 架构

APK 是 Android WebView 客户端，不在手机内运行 Python/Robyn 后端。研判、数据源和 SQLite 仍由电脑上的 Lumo Trade 服务负责。手机首次打开时填写电脑局域网 IPv4、端口，或完整的服务器 URL。

电脑服务仍默认只允许本机访问。要允许手机连接，需要明确开启局域网监听；不要把 7070 端口映射到公网，也不要在路由器设置端口转发。

## 电脑端配置（同一局域网）

在项目根目录创建 `.env`，写入：

```dotenv
LUMO_BIND_ADDRESS=0.0.0.0
```

或者双击项目根目录的 `start_server_for_apk.bat` 临时启动局域网监听。然后重建/启动服务：

```powershell
docker compose up -d --build
```

用 `ipconfig` 查电脑当前 Wi-Fi 网卡的 IPv4 地址。在 Windows 防火墙中，只允许“专用网络”访问 TCP 7070；不要建立“公用网络”或公网入站规则。手机与电脑连接同一 Wi-Fi 后，在 APK 中填写 `电脑IPv4:7070`。

若 Windows 防火墙阻止连接，需要添加仅限专用网络的入站规则；公司、访客 Wi-Fi 可能启用了设备隔离，此时同网段设备也无法互连。

## 使用域名隧道

APK 首次启动默认连接 `http://h4d6d9fa.natappfree.cc/`，也可在“服务器”按钮中填写完整 URL。如果 natapp 客户端运行在这台电脑上，把隧道目标设为 `127.0.0.1:7070`，无需启用 `start_server_for_apk.bat` 的局域网监听。隧道会把服务暴露到公网；当前项目没有为整套 API 加登录认证，不要直接使用未受保护的公网隧道。使用隧道前，应先在入口增加 HTTPS、身份认证和访问限制。若域名变化，可在客户端切换服务器地址。

用户更新的 `http://h4d6d9fa.natappfree.cc/` 已从开发环境检查到 HTTP 200，返回 Lumo Trade 首页。其 HTTPS 地址当前未能建立 TLS 连接，因此 Android 客户端应先填写 HTTP 地址；正式长期使用前应配置 HTTPS。该公开隧道当前未做应用级登录认证，避免在公网中传输敏感数据或开放给他人访问。

## 用 Docker 构建 APK

宿主机只需要 Docker Desktop 正常运行；JDK、Gradle 和 Android SDK 都由单独的构建容器提供，不会改动运行研判服务的 `compose.yaml`。在项目根目录执行：

```powershell
docker compose -f compose.android.yaml run --build --rm android-builder
```

第一次运行时，终端会提示你阅读并接受 Android SDK license，然后下载 Android Platform 35 和 Build Tools。接受后继续构建；SDK license 和 Gradle 缓存会保存在 Docker volume 中，后续构建不必重复下载或确认。构建输出在：

```text
mobile-android/app/build/outputs/apk/debug/app-debug.apk
```

如果本机已经安装 Android Studio、JDK 17 和 Android SDK Platform 35，也可在 Android Studio 打开 `mobile-android/`，运行 `app:assembleDebug`；或者用本机 Gradle 执行：

```powershell
gradle :app:assembleDebug
```

首次运行需在手机上允许安装此 APK。debug APK 用于自用安装；正式分发应生成并保管独立签名密钥，再构建签名 release APK。

## 当前边界

- APK 保存最近一次电脑服务器地址；电脑 DHCP 地址变化后，可在顶栏“服务器”中更新。
- 电脑必须开机、Docker 服务运行，手机才能访问数据。
- HTTP 明文连接仅适用于受信任的家庭/办公局域网；不应通过公网暴露。若将来需要外网访问，应先配置 HTTPS、登录认证和访问控制。
- Android 页面使用现有响应式研判首页；部分桌面专属功能可能不适合手机屏幕，后续可单独优化移动布局。
