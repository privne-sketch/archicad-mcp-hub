package io.github.privne.archicadhub

import android.content.Context
import android.speech.tts.TextToSpeech
import java.util.Locale

/**
 * The phone answers aloud: the agent's sentences are spoken, not only shown.
 *
 * Two voices answer - a woman's and a man's - and the choice is remembered. Both come from a
 * neural model that lives inside the application (see [NeuralTts]); the phone's own
 * text-to-speech is only the fallback for a device where the model will not load.
 */
class Tts(context: Context, onReady: (() -> Unit)? = null) {
    private val app = context.applicationContext
    private val prefs = app.getSharedPreferences("archicad_hub", Context.MODE_PRIVATE)
    private var fallback: TextToSpeech? = null
    private var fallbackReady = false

    /** Which voice is answering: «female» or «male». */
    private var chosen = prefs.getString("voice_slot", "female") ?: "female"
    private var rate = prefs.getFloat("rate_$chosen", 1.0f)

    init {
        NeuralTts.prepare(app)
        if (!NeuralTts.available(app)) openFallback()
        onReady?.invoke()
    }

    private fun openFallback() {
        fallback = TextToSpeech(app) { status ->
            fallbackReady = status == TextToSpeech.SUCCESS
            fallback?.language = Locale.forLanguageTag("ru-RU")
        }
    }

    /** «supertonic» when the model answers, «system» when the phone's own voice has to. */
    fun engine(): String =
        if (NeuralTts.broken || !NeuralTts.available(app)) "system" else "supertonic"

    fun slot(): String = chosen

    /** The model's name for the answering voice: F5 for a woman, M5 for a man. */
    fun voice(): String = if (chosen == "male") NeuralTts.MALE_NAME else NeuralTts.FEMALE_NAME

    /** «female» or «male»: the same words in two different voices. */
    fun setSlot(slot: String) {
        chosen = if (slot.equals("male", ignoreCase = true)) "male" else "female"
        prefs.edit().putString("voice_slot", chosen).apply()
        rate = prefs.getFloat("rate_$chosen", 1.0f)
    }

    /** The pace of speech, 0.5 … 1.6; the voices keep their own pitch. */
    fun setRate(value: Float) {
        rate = value.coerceIn(0.5f, 1.6f)
        prefs.edit().putFloat("rate_$chosen", rate).apply()
    }

    fun rate(): Float = rate

    fun speak(text: String) {
        if (text.isBlank()) return
        if (NeuralTts.speak(app, text, chosen, rate)) return
        if (fallback == null) openFallback()
        if (!fallbackReady) return
        fallback?.setPitch(if (chosen == "male") 0.8f else 1.12f)
        fallback?.setSpeechRate(rate)
        fallback?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "archicad-answer")
    }

    fun stop() {
        NeuralTts.stop()
        fallback?.stop()
    }

    fun destroy() {
        stop()
        fallback?.shutdown()
        fallback = null
    }
}
