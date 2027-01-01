package io.github.privne.archicadhub

import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface
import org.json.JSONArray
import org.json.JSONObject

/**
 * The two objects the page can call: the phone's microphone and the phone's voice.
 *
 * The page (`/mobile`) is written for any browser and uses `webkitSpeechRecognition` and
 * `speechSynthesis` when the browser has them. Inside the app the objects below replace both:
 * `NativeSpeech.start()` begins a session and the recognized phrase comes back to
 * `window.onNativeSpeech(text)`; `NativeTts` speaks and, unlike a browser, lets the page choose
 * one of the phone's own voices.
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

    /** The phone's voices as JSON, best first: the page builds its picker from this. */
    @JavascriptInterface
    fun voices(): String {
        val list = JSONArray()
        tts.voices().forEach { voice ->
            val item = JSONObject()
            voice.forEach { (key, value) -> item.put(key, value) }
            list.put(item)
        }
        return list.toString()
    }

    @JavascriptInterface
    fun setVoice(name: String) {
        tts.setVoice(name)
    }

    @JavascriptInterface
    fun currentVoice(): String = tts.currentVoice()
}
