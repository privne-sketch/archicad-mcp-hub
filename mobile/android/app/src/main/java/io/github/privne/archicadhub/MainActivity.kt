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

    /** The page bundled with the application: demo mode works without any server. */
    private val demoPage = "file:///android_asset/demo.html?demo=1"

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
                runOnUiThread {
                    Toast.makeText(
                        this@MainActivity,
                        "Сервер не отвечает — открыл демо-режим.",
                        Toast.LENGTH_LONG,
                    ).show()
                    view.loadUrl(demoPage)
                }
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

        tts = Tts(this)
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
        webView.addJavascriptInterface(NativeApp(this), "NativeApp")

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MICROPHONE_REQUEST)
        }
        webView.loadUrl(if (demoOnly || server == null) demoPage else server.mobileUrl)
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
        speech.destroy()
        tts.destroy()
        webView.destroy()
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
