package io.github.privne.archicadhub

import android.content.Context
import android.speech.tts.TextToSpeech
import android.speech.tts.Voice as TtsVoice
import java.util.Locale

/**
 * The phone answers aloud: the agent's sentences are spoken, not only shown.
 *
 * The voice is chosen, not assumed: a phone carries a dozen voices, and the room should hear the
 * one the user likes. The choice is kept in the preferences and applied again on the next start.
 */
class Tts(context: Context, onReady: (() -> Unit)? = null) {
    private var engine: TextToSpeech? = null
    private var ready = false
    private val prefs = context.getSharedPreferences("archicad_hub", Context.MODE_PRIVATE)

    /** Which of the two voices is answering: «female» or «male». */
    private var chosen = prefs.getString("voice_slot", "female") ?: "female"

    private var voiceName: String
    private var pitch: Float
    private var rate: Float

    init {
        voiceName = prefs.getString("voice_$chosen", "") ?: ""
        pitch = prefs.getFloat("pitch_$chosen", if (chosen == "male") 0.80f else 1.12f)
        rate = prefs.getFloat("rate_$chosen", if (chosen == "male") 0.95f else 1.0f)
        engine = TextToSpeech(context) { status ->
            ready = status == TextToSpeech.SUCCESS
            if (ready) {
                engine?.language = Locale.forLanguageTag("ru-RU")
                applyVoice()
            }
            onReady?.invoke()
        }
    }

    /** Every voice the phone offers, best first: the page shows them in its settings. */
    fun voices(): List<Map<String, String>> {
        val current = engine ?: return emptyList()
        return current.voices
            .sortedWith(compareByDescending<TtsVoice> { it.quality }.thenBy { it.name })
            .map { voice ->
                mapOf(
                    "name" to voice.name,
                    "locale" to voice.locale?.toLanguageTag().orEmpty(),
                    "quality" to voice.quality.toString(),
                    "network" to voice.isNetworkConnectionRequired.toString(),
                )
            }
    }

    fun currentVoice(): String = voiceName

    fun setVoice(name: String) {
        voiceName = name
        prefs.edit().putString("voice_$chosen", name).apply()
        applyVoice()
    }

    /** «female» or «male»: the same words in two different voices. */
    fun slot(): String = chosen

    /** Switch the answering voice; the choice and its tuning are remembered per voice. */
    fun setSlot(slot: String) {
        chosen = if (slot.equals("male", ignoreCase = true)) "male" else "female"
        prefs.edit().putString("voice_slot", chosen).apply()
        voiceName = prefs.getString("voice_$chosen", "") ?: ""
        pitch = prefs.getFloat("pitch_$chosen", if (chosen == "male") 0.80f else 1.12f)
        rate = prefs.getFloat("rate_$chosen", if (chosen == "male") 0.95f else 1.0f)
        applyVoice()
    }

    /** Higher pitch sounds lighter, lower sounds heavier - it is what makes a voice masculine. */
    fun setPitch(value: Float) {
        pitch = value.coerceIn(0.5f, 2.0f)
        prefs.edit().putFloat("pitch_$chosen", pitch).apply()
        applyVoice()
    }

    fun setRate(value: Float) {
        rate = value.coerceIn(0.5f, 2.0f)
        prefs.edit().putFloat("rate_$chosen", rate).apply()
        applyVoice()
    }

    fun pitch(): Float = pitch

    fun rate(): Float = rate

    private fun applyVoice() {
        if (!ready) return
        engine?.setPitch(pitch)
        engine?.setSpeechRate(rate)
        if (voiceName.isEmpty()) return
        val voice = engine?.voices?.firstOrNull { it.name == voiceName } ?: return
        engine?.voice = voice
        engine?.language = voice.locale ?: Locale.forLanguageTag("ru-RU")
    }

    fun speak(text: String) {
        if (!ready) return
        applyVoice()
        engine?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "archicad-answer")
    }

    fun stop() {
        engine?.stop()
    }

    fun destroy() {
        engine?.shutdown()
        engine = null
    }
}
