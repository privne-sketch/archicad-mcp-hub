package io.github.privne.archicadhub

import android.content.Context
import android.speech.tts.TextToSpeech
import java.util.Locale

/** The phone answers aloud: the plan and the agent's short replies are spoken, not read. */
class Tts(context: Context) {
    private var engine: TextToSpeech? = null
    private var ready = false

    init {
        engine = TextToSpeech(context) { status ->
            ready = status == TextToSpeech.SUCCESS
            if (ready) {
                engine?.language = Locale.forLanguageTag("ru-RU")
            }
        }
    }

    fun speak(text: String) {
        if (!ready) return
        engine?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "archicad-plan")
    }

    fun stop() {
        engine?.stop()
    }

    fun destroy() {
        engine?.shutdown()
        engine = null
    }
}
