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
    private var voiceName: String
    private val prefs = context.getSharedPreferences("archicad_hub", Context.MODE_PRIVATE)

    init {
        voiceName = prefs.getString("voice", "") ?: ""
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
        prefs.edit().putString("voice", name).apply()
        applyVoice()
    }

    private fun applyVoice() {
        if (!ready || voiceName.isEmpty()) return
        val chosen = engine?.voices?.firstOrNull { it.name == voiceName } ?: return
        engine?.voice = chosen
        engine?.language = chosen.locale ?: Locale.forLanguageTag("ru-RU")
    }

    fun speak(text: String) {
        if (!ready) return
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
