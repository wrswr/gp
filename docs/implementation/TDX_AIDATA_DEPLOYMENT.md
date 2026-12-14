# Tongdaxin AiData deployment

The project uses the documented `tdxaidata.tqs.get_market_data` interface for
unadjusted daily OHLCV. The provider does not require the Tongdaxin desktop
client. The SDK is pinned in the source, Docker, and desktop-backend dependency
sets; the PyInstaller hook collects the native library for the build platform.

## Configure a deployment

1. Install/enable the Tongdaxin AiData data-service subscription and create a
   data-service Key in the Tongdaxin account portal.
2. Keep the Key outside source control and outside the container image. In a
   Docker deployment, the persistent config directory is `./runtime/config`.
   Create `./runtime/config/tdxaidata/TdxAiData.ini` with the vendor's INI
   format and Key. On the first authorized data request, the adapter copies the
   platform library and default INI there, preserving an existing user INI.
3. Configure the project's source-rights registry for the actual account,
   terms, and approved use. The default registry deliberately blocks requests
   while licensee or usage permissions are unconfirmed.
4. Add `tdx_aidata` to the daily source order in the user config when ready.

The SDK's `TdxAiData.ini` and native library are runtime assets. No service Key
is included in the repository or packaged image. Desktop deployments should
set `KRONOS_CONFIG_DIR` to a writable user-data directory so the INI persists
across application upgrades.
