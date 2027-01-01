package io.github.privne.archicadhub

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface

/**
 * The two objects the page can call: the phone's microphone and the phone's voice.
 *
 * The page (`/mobile`) is written for any browser and uses `webkitSpeechRecognition` when the
 * browser has it. Inside the app the objects below replace it: `NativeSpeech.start()` begins a
 * session, and the recognized phrase comes back to `window.onNativeSpeech(text)`.
 */
class NativeSpeech(
    private val speech: Speech,
    context: Context,
) {
    // The JavaScript bridge runs on its own thread; SpeechRecognizer wants the main one.
    private val main = Handler(Looper.getMainLooper())

    @JavascriptInterface
    fun start() {
        main.post { speech.start() }
    }

    @JavascriptInterface
    fun stop() {
        main.post { speech.stop() }
    }
}

class NativeTts(private val tts: Tts) {
    @JavascriptInterface
    fun speak(text: String) {
        tts.speak(text)
    }

    @JavascriptInterface
    fun stop() {
        tts.stop()
    }
}
