package io.github.privne.archicadhub

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import com.k2fsa.sherpa.onnx.GenerationConfig
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsSupertonicModelConfig
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * The answering voice: SuperTonic 3, a neural network that runs on the phone itself.
 *
 * The model (Supertone, about 130 MB in int8) is bundled with the application and spoken
 * through sherpa-onnx, so an answer costs no network round trip and sounds the same on every
 * phone. Of the ten voices in the model two are kept - a woman's and a man's - and the sound
 * starts as soon as the first sentence is ready, not after the whole answer.
 *
 * If the model cannot be loaded (a phone without memory, a damaged image), [broken] turns
 * true and the caller speaks with the phone's own text-to-speech instead.
 */
object NeuralTts {

    /** The two voices kept from the ten in the model: F5 is a woman, M5 is a man. */
    val SPEAKERS = mapOf("female" to 4, "male" to 9)
    const val FEMALE_NAME = "F5"
    const val MALE_NAME = "M5"
    private const val DIR = "tts"
    private const val STEPS = 8
    private const val GAIN = 2.0f          // the model speaks quietly: about -24 dBFS
    private const val TAG = "ArchicadTts"

    private val lock = Object()
    private val worker = Executors.newSingleThreadExecutor { task ->
        Thread(task, "archicad-voice").apply { isDaemon = true }
    }
    private var engine: OfflineTts? = null
    private var failed = false
    private var session: AtomicBoolean? = null
    private var track: AudioTrack? = null

    /** True while the model is in memory and answering. */
    val ready: Boolean get() = synchronized(lock) { engine != null }

    /** True once loading has failed on this phone; the system voice has to do. */
    val broken: Boolean get() = synchronized(lock) { failed }

    /** The model travels inside the application: true unless the assets were not built in. */
    fun available(context: Context): Boolean = runCatching {
        context.applicationContext.assets.open("$DIR/tts.json").close()
        true
    }.getOrDefault(false)

    /** Load the model now (a few seconds) rather than at the first answer. */
    fun prepare(context: Context) {
        synchronized(lock) {
            if (failed || engine != null || !available(context)) return
            worker.execute { obtain(context) }
        }
    }

    private fun obtain(context: Context): OfflineTts? = synchronized(lock) {
        if (failed) return null
        engine?.let { return it }
        fun path(name: String) = "$DIR/$name"
        val config = OfflineTtsConfig(
            model = OfflineTtsModelConfig(
                supertonic = OfflineTtsSupertonicModelConfig(
                    durationPredictor = path("duration_predictor.int8.onnx"),
                    textEncoder = path("text_encoder.int8.onnx"),
                    vectorEstimator = path("vector_estimator.int8.onnx"),
                    vocoder = path("vocoder.int8.onnx"),
                    ttsJson = path("tts.json"),
                    unicodeIndexer = path("unicode_indexer.bin"),
                    voiceStyle = path("voice.bin"),
                ),
                numThreads = 2,
                debug = false,
                provider = "cpu",
            ),
        )
        try {
            OfflineTts(context.applicationContext.assets, config).also { engine = it }
        } catch (error: Throwable) {
            // OutOfMemoryError, UnsatisfiedLinkError or the library's own "Invalid
            // OfflineTtsConfig": the phone keeps answering, just with its own voice.
            android.util.Log.w(TAG, "SuperTonic 3 did not load: $error")
            failed = true
            null
        }
    }

    /**
     * Speak the text with the model; the sound starts before the whole answer exists.
     * `onState` hears true when the sound begins and false when it has ended (or was stopped),
     * so the microphone can be closed for exactly that time and not pick the answer up.
     * Returns false when the model cannot be used and somebody else should speak.
     */
    fun speak(
        context: Context,
        text: String,
        slot: String,
        speed: Float,
        onState: ((Boolean) -> Unit)? = null,
    ): Boolean {
        val tts: OfflineTts = synchronized(lock) {
            if (failed) return false
            engine ?: run {
                if (!available(context)) return false
                // Loading on the voice thread keeps the page responsive; the answer follows.
                worker.execute {
                    obtain(context)?.let { speak(context, text, slot, speed, onState) }
                        ?: onState?.invoke(false)
                }
                return true
            }
        }
        stop()
        val mine = AtomicBoolean(false)
        val rate = tts.sampleRate()
        val stream = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(rate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build(),
            )
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setBufferSizeInBytes(rate)        // half a second of sixteen-bit mono
            .build()
        synchronized(lock) {
            session = mine
            track = stream
        }
        val config = GenerationConfig(
            sid = SPEAKERS[slot] ?: SPEAKERS.getValue("female"),
            speed = speed,
            numSteps = STEPS,
            extra = mapOf("lang" to "ru"),
        )
        worker.execute {
            try {
                stream.play()
                onState?.invoke(true)
                tts.generateWithConfigAndCallback(text, config) { samples ->
                    if (mine.get()) {
                        0
                    } else {
                        stream.write(pcm(samples), 0, samples.size, AudioTrack.WRITE_BLOCKING)
                        1
                    }
                }
                stream.stop()
            } catch (error: Throwable) {
                android.util.Log.w(TAG, "SuperTonic 3 did not speak: $error")
            } finally {
                runCatching { stream.release() }
                onState?.invoke(false)
                synchronized(lock) {
                    if (session === mine) {
                        session = null
                        track = null
                    }
                }
            }
        }
        return true
    }

    /** Stop the sentence being spoken and the one being generated. */
    fun stop() {
        val current = synchronized(lock) { session }
        current?.set(true)
        // A generation blocked on a full buffer returns at once once the track is paused.
        runCatching { synchronized(lock) { track }?.pause() }
    }

    private fun pcm(samples: FloatArray): ShortArray {
        val out = ShortArray(samples.size)
        for (index in samples.indices) {
            val value = samples[index] * GAIN
            out[index] = (value.coerceIn(-1f, 1f) * Short.MAX_VALUE).toInt().toShort()
        }
        return out
    }
}
