package io.github.privne.archicadhub

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast

/**
 * The whole app is one WebView with the bridge's page in it.
 *
 * The page (`/mobile` on the computer) is the client: a microphone button, the recognized phrase,
 * the plan, «Выполнить», and the TV controls. The app adds what a browser cannot do - the
 * platform speech recognizer and text-to-speech - through `NativeSpeech` and `NativeTts`.
 */
class MainActivity : Activity() {

    private lateinit var webView: WebView
    private lateinit var speech: Speech
    private lateinit var tts: Tts
    private lateinit var nativeApp: NativeApp

    /** The page bundled with the application: demo mode works without any server. */
    private val demoPage = "file:///android_asset/demo.html"

    /** True once the bundled page is on screen: the fallback must never loop on itself. */
    private var demoActive = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val server = Server.load(this)
        val demoOnly = intent.getBooleanExtra("demo", false)
        if (server == null && !demoOnly) {
            // No computer yet: open the bundled page and let the person try the application.
            startActivity(Intent(this, ServerActivity::class.java))
            finish()
            return
        }

        webView = WebView(this)
        setContentView(webView)
        webView.settings.javaScriptEnabled = true
        webView.settings.domStorageEnabled = true
        webView.settings.mediaPlaybackRequiresUserGesture = false
        webView.webViewClient = object : WebViewClient() {
            override fun onReceivedError(
                view: WebView,
                request: android.webkit.WebResourceRequest,
                error: android.webkit.WebResourceError,
            ) {
                if (!request.isForMainFrame) return
                runOnUiThread { openDemo("Сервер не отвечает — открыл демо-режим.") }
            }
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                // The page may ask for the microphone itself (browsers do it this way).
                if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) ==
                    PackageManager.PERMISSION_GRANTED
                ) {
                    request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                } else {
                    request.deny()
                }
            }
        }

        tts = Tts(this) { speaking -> runOnUiThread { webView.evaluateJavascript(
            "window.onNativeTtsState && window.onNativeTtsState($speaking);", null) } }
        speech = Speech(
            context = this,
            onText = { text -> runOnUiThread { webView.evaluateJavascript(
                "window.onNativeSpeech(${quote(text)});", null) } },
            onState = { active -> runOnUiThread { webView.evaluateJavascript(
                "window.onNativeSpeechState($active);", null) } },
            onError = { message -> runOnUiThread {
                Toast.makeText(this, message, Toast.LENGTH_SHORT).show() } },
        )
        webView.addJavascriptInterface(NativeSpeech(speech), "NativeSpeech")
        webView.addJavascriptInterface(NativeTts(tts), "NativeTts")
        nativeApp = NativeApp(this)
        webView.addJavascriptInterface(nativeApp, "NativeApp")

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MICROPHONE_REQUEST)
        }
        if (demoOnly || server == null) openDemo(null) else webView.loadUrl(server.mobileUrl)
    }

    /**
     * The bundled page, in demo mode. The page itself has no query string to read - WebView
     * does not pass one to an asset - so the application tells it through `NativeApp.isDemo()`.
     */
    private fun openDemo(toast: String?) {
        if (demoActive) return
        demoActive = true
        if (::nativeApp.isInitialized) nativeApp.setDemo(true)
        toast?.let { Toast.makeText(this, it, Toast.LENGTH_LONG).show() }
        if (::webView.isInitialized) webView.loadUrl(demoPage)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == MICROPHONE_REQUEST &&
            grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED
        ) {
            Toast.makeText(this, "Без микрофона голосом не получится", Toast.LENGTH_LONG).show()
        }
    }

    override fun onDestroy() {
        // Nothing is created when the screen hands over to the server settings: check first.
        if (::speech.isInitialized) speech.destroy()
        if (::tts.isInitialized) tts.destroy()
        if (::webView.isInitialized) webView.destroy()
        super.onDestroy()
    }

    private fun quote(text: String): String = "\"" + text
        .replace("\\", "\\\\")
        .replace("\"", "\\\"")
        .replace("\n", "\\n") + "\""

    private companion object {
        const val MICROPHONE_REQUEST = 41
    }
}
