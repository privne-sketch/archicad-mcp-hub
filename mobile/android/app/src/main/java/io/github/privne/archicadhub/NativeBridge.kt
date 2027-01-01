package io.github.privne.archicadhub

import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface
import org.json.JSONObject

/**
 * The two objects the page can call: the phone's microphone and the phone's voice.
 *
 * The page (`/mobile`) is written for any browser and uses `webkitSpeechRecognition` and
 * `speechSynthesis` when the browser has them. Inside the app the objects below replace both:
 * `NativeSpeech.start()` begins a session and the recognized phrase comes back to
 * `window.onNativeSpeech(text)`; `NativeTts` speaks with the neural model bundled in the
 * application and lets the page choose between a woman's and a man's voice.
 */
class NativeSpeech(private val speech: Speech) {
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

    /** Which voice is answering: «female» or «male». */
    @JavascriptInterface
    fun slot(): String = tts.slot()

    @JavascriptInterface
    fun setSlot(slot: String) {
        tts.setSlot(slot)
    }

    /** The pace of speech as text, 0.5 … 1.6. */
    @JavascriptInterface
    fun setRate(value: String) {
        tts.setRate(value.toFloatOrNull() ?: 1f)
    }

    /** The answering voice and its tuning as JSON: the page shows it as two choices. */
    @JavascriptInterface
    fun tuning(): String = JSONObject()
        .put("slot", tts.slot())
        .put("voice", tts.voice())
        .put("engine", tts.engine())
        .put("rate", tts.rate().toDouble())
        .toString()
}
