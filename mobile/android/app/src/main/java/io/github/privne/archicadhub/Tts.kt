package io.github.privne.archicadhub

import android.content.Context
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.util.Locale

/**
 * The phone answers aloud: the agent's sentences are spoken, not only shown.
 *
 * Two voices answer - a woman's and a man's - and the choice is remembered. Both come from a
 * neural model that lives inside the application (see [NeuralTts]); the phone's own
 * text-to-speech is only the fallback for a device where the model will not load.
 *
 * Whoever listens to [onState] knows when the sound starts and when it stops, and closes the
 * microphone for that time - otherwise the phone hears its own answer and takes it for the
 * next question.
 */
class Tts(context: Context, private val onState: ((Boolean) -> Unit)? = null) {
    private val app = context.applicationContext
    private val prefs = app.getSharedPreferences("archicad_hub", Context.MODE_PRIVATE)
    private var fallback: TextToSpeech? = null
    private var fallbackReady = false
    private var waiting: String? = null

    /** Which voice is answering: «female» or «male». */
    private var chosen = prefs.getString("voice_slot", "female") ?: "female"
    private var rate = prefs.getFloat("rate_$chosen", 1.0f)

    init {
        NeuralTts.prepare(app)
        if (!NeuralTts.available(app)) openFallback()
    }

    private fun openFallback() {
        fallback = TextToSpeech(app) { status ->
            fallbackReady = status == TextToSpeech.SUCCESS
            fallback?.language = Locale.forLanguageTag("ru-RU")
            waiting?.let { speakWithFallback(it) }
            waiting = null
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
        if (NeuralTts.speak(app, text, chosen, rate, onState)) return
        speakWithFallback(text)
    }

    private fun speakWithFallback(text: String) {
        val engine = fallback ?: openFallback().let { fallback } ?: return
        if (!fallbackReady) {
            waiting = text            // the phone's voice is still starting: the sentence waits
            return
        }
        engine.setPitch(if (chosen == "male") 0.8f else 1.12f)
        engine.setSpeechRate(rate)
        engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String?) {
                onState?.invoke(true)
            }

            override fun onDone(utteranceId: String?) {
                onState?.invoke(false)
            }

            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String?) {
                onState?.invoke(false)
            }
        })
        if (engine.speak(text, TextToSpeech.QUEUE_FLUSH, null, "archicad-answer") !=
            TextToSpeech.SUCCESS
        ) {
            onState?.invoke(false)
        }
    }

    fun stop() {
        NeuralTts.stop()
        fallback?.stop()
        onState?.invoke(false)
    }

    fun destroy() {
        stop()
        fallback?.shutdown()
        fallback = null
    }
}
