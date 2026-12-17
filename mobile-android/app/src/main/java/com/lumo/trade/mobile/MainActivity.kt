package com.lumo.trade.mobile

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.InputMethodManager
import android.content.Context
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView

class MainActivity : Activity() {
    private companion object {
        const val DEFAULT_SERVER_URL = ""
        const val LEGACY_DEFAULT_SERVER_URL = "http://h4d6d9fa.natappfree.cc/"
    }

    private lateinit var root: LinearLayout
    private lateinit var webView: WebView
    private lateinit var progress: ProgressBar
    private lateinit var addressInput: EditText
    private lateinit var statusText: TextView
    private lateinit var connectButton: Button
    private var serverOrigin: Uri? = null
    private var contentVisible = false

    private val preferences by lazy { getSharedPreferences("server", MODE_PRIVATE) }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = Color.rgb(247, 249, 252)
        window.navigationBarColor = Color.rgb(247, 249, 252)
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR

        root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.rgb(247, 249, 252))
        }
        setContentView(root)

        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            settings.useWideViewPort = true
            settings.loadWithOverviewMode = true
            settings.setSupportZoom(true)
            settings.builtInZoomControls = true
            settings.displayZoomControls = false
            settings.textZoom = 100
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            webViewClient = object : WebViewClient() {
                override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                    this@MainActivity.progress.visibility = View.VISIBLE
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    this@MainActivity.progress.visibility = View.GONE
                    applyDesktopViewport(view)
                }

                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                    val target = request?.url ?: return false
                    val origin = serverOrigin ?: return true
                    if (target.scheme == origin.scheme && target.host == origin.host && target.port == origin.port) {
                        return false
                    }
                    if (target.scheme == "https") {
                        startActivity(Intent(Intent.ACTION_VIEW, target))
                    }
                    return true
                }
            }
        }

        val saved = preferences.getString("base_url", DEFAULT_SERVER_URL).orEmpty()
        val migratedLegacyDefault = saved.trimEnd('/').equals(
            LEGACY_DEFAULT_SERVER_URL.trimEnd('/'), ignoreCase = true
        )
        if (migratedLegacyDefault) preferences.edit().remove("base_url").apply()
        if (saved.isNotBlank() && !migratedLegacyDefault) {
            connect(saved)
        } else {
            showConnectionForm("")
        }
    }

    private fun showConnectionForm(initial: String) {
        contentVisible = false
        root.removeAllViews()
        val panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(28), dp(24), dp(24))
            gravity = Gravity.CENTER_VERTICAL
        }
        panel.addView(text("Lumo Trade", 26, Color.rgb(23, 32, 51), true))
        panel.addView(text("连接运行在电脑上的研判服务", 16, Color.rgb(82, 96, 116), false), marginTop(8))
        panel.addView(text("手动填写服务器地址。公网访问请使用 HTTPS；HTTP 仅用于可信局域网测试。", 14, Color.rgb(100, 116, 139), false), marginTop(20))

        addressInput = EditText(this).apply {
            isSingleLine = true
            hint = "服务器地址，例如 https://example.com 或 192.168.1.20:7070"
            setText(initial)
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
            setPadding(dp(14), dp(12), dp(14), dp(12))
            setBackgroundColor(Color.WHITE)
        }
        panel.addView(addressInput, marginTop(18))

        statusText = text("首次连接需手动填写；公网服务建议配置 HTTPS", 13, Color.rgb(100, 116, 139), false)
        panel.addView(statusText, marginTop(10))
        connectButton = Button(this).apply {
            text = "连接服务器"
            setOnClickListener {
                val input = addressInput.text.toString().trim()
                (getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager)
                    .hideSoftInputFromWindow(addressInput.windowToken, 0)
                connect(input)
            }
        }
        panel.addView(connectButton, marginTop(18))
        root.addView(panel, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
    }

    private fun connect(value: String) {
        val normalized = normalizeAddress(value)
        if (normalized == null) {
            if (::statusText.isInitialized) statusText.text = "地址格式不正确，请填写电脑局域网 IP 和端口，例如 192.168.1.20:7070"
            else showConnectionForm(value)
            return
        }

        serverOrigin = Uri.parse(normalized)
        preferences.edit().putString("base_url", normalized).apply()
        if (!contentVisible) showWebContent()
        webView.loadUrl("$normalized/")
    }

    private fun showWebContent() {
        contentVisible = true
        root.removeAllViews()
        val toolbar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(12), dp(4), dp(8), dp(4))
            setBackgroundColor(Color.WHITE)
        }
        toolbar.addView(text("Lumo Trade", 16, Color.rgb(23, 32, 51), true), LinearLayout.LayoutParams(0, dp(48), 1f).apply { gravity = Gravity.CENTER_VERTICAL })
        val changeServer = Button(this).apply {
            text = "服务器"
            setOnClickListener { showConnectionForm(serverOrigin?.toString().orEmpty()) }
        }
        toolbar.addView(changeServer)
        root.addView(toolbar, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(56)))

        progress = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = true
            visibility = View.VISIBLE
        }
        root.addView(progress, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(3)))
        root.addView(webView, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
    }

    private fun applyDesktopViewport(view: WebView?) {
        view?.evaluateJavascript(
            """(() => {
                let viewport = document.querySelector('meta[name="viewport"]');
                if (!viewport) {
                    viewport = document.createElement('meta');
                    viewport.name = 'viewport';
                    document.head.appendChild(viewport);
                }
                viewport.content = 'width=1280, initial-scale=1.0, maximum-scale=5.0, user-scalable=yes';
                window.dispatchEvent(new Event('resize'));
            })();""".trimIndent(),
            null
        )
    }

    private fun normalizeAddress(raw: String): String? {
        if (raw.isBlank()) return null
        val candidate = if (raw.contains("://")) raw else "http://$raw"
        val uri = runCatching { Uri.parse(candidate) }.getOrNull() ?: return null
        val scheme = uri.scheme?.lowercase() ?: return null
        val host = uri.host ?: return null
        if (scheme !in setOf("http", "https") || host.isBlank() || uri.userInfo != null) return null
        val port = if (uri.port == -1) if (scheme == "https") 443 else 80 else uri.port
        if (port !in 1..65535) return null
        return Uri.Builder().scheme(scheme).encodedAuthority("$host:$port").build().toString().trimEnd('/')
    }

    private fun text(value: String, size: Int, color: Int, bold: Boolean): TextView = TextView(this).apply {
        text = value
        textSize = size.toFloat()
        setTextColor(color)
        if (bold) setTypeface(typeface, android.graphics.Typeface.BOLD)
    }

    private fun marginTop(value: Int) = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
        topMargin = dp(value)
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (::webView.isInitialized && webView.canGoBack()) webView.goBack() else super.onBackPressed()
    }
}
