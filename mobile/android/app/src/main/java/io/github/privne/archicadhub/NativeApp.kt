package io.github.privne.archicadhub

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.webkit.JavascriptInterface
import org.json.JSONArray
import org.json.JSONObject

/**
 * The few things a page cannot do for itself: open the phone's settings, change the server's
 * address, copy a link for the television, and look for that television on the Wi-Fi.
 *
 * The page asks through `window.NativeApp`; in a plain browser these calls are absent and the
 * page says so instead of failing silently.
 */
class NativeApp(private val activity: Activity) {
    private val main = Handler(Looper.getMainLooper())
    private val demo = DemoServer(card())

    /** The test card as a picture: a television opens it without any browser. */
    private fun card(): ByteArray = runCatching {
        activity.assets.open("testcard.jpg").use { it.readBytes() }
    }.getOrDefault(ByteArray(0))

    @Volatile
    private var demoActive = false

    /** The application answers this before the page asks: «am I running without a server?». */
    fun setDemo(active: Boolean) {
        demoActive = active
    }

    @JavascriptInterface
    fun isDemo(): Boolean = demoActive

    @JavascriptInterface
    fun openWifiSettings() {
        main.post {
            runCatching {
                activity.startActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
            }
        }
    }

    @JavascriptInterface
    fun openServerSettings() {
        main.post {
            runCatching {
                activity.startActivity(Intent(activity, ServerActivity::class.java))
            }
        }
    }

    @JavascriptInterface
    fun copy(text: String) {
        main.post {
            runCatching {
                val clipboard = activity.getSystemService(Context.CLIPBOARD_SERVICE)
                    as ClipboardManager
                clipboard.setPrimaryClip(ClipData.newPlainText("Archicad Hub", text))
            }
        }
    }

    /** The television's test card, served by this phone: demo mode without a server. */
    @JavascriptInterface
    fun startDemoTv(): String? = demo.start()

    @JavascriptInterface
    fun stopDemoTv() {
        main.post { demo.stop() }
    }

    /** Did the television ask for the card yet? The page shows the answer instead of silence. */
    @JavascriptInterface
    fun demoTvStatus(): String = demo.status()

    /** The same card as a JPEG, for a television that is told to open it (DLNA). */
    @JavascriptInterface
    fun demoCardUrl(): String? {
        val address = demo.start() ?: return null
        return address.replace("/tv", "/card.jpg")
    }

    /** Every television in the room that can be told to open an address. */
    @JavascriptInterface
    fun dlnaTvs(): String = runCatching {
        Dlna(activity).renderersJson()
    }.getOrElse { error -> JSONArray().put(JSONObject().put("error", error.message.toString())).toString() }

    /** The scan with its story: ``tvs``, ``how`` they were found and a ``note`` for the person.
     *  ``hint`` is the television's address if the person knows it - the question is then put to
     *  it directly when the room does not answer the multicast one. */
    @JavascriptInterface
    fun dlnaScan(hint: String?): String = runCatching {
        Dlna(activity).scan(hint).toString()
    }.getOrElse { error ->
        JSONObject().put("tvs", JSONArray()).put("how", "none")
            .put("note", "Поиск не удался: " + error.message).toString()
    }

    /** Tell one television: open this address and play it. */
    @JavascriptInterface
    fun dlnaPush(control: String, url: String, mime: String, title: String): String {
        return try {
            Dlna(activity).push(control, url, mime, title)
            JSONObject().put("ok", true).put("answer", "отправлено").toString()
        } catch (error: Exception) {
            JSONObject().put("ok", false).put("error", error.message ?: "телевизор не ответил")
                .toString()
        }
    }

    /** The television on this Wi-Fi, as SSDP saw it: an answer for the page's «Найти телевизор». */
    @JavascriptInterface
    fun findTv(): String {
        val found = runCatching { Discovery.findTvs() }.getOrDefault(emptyList())
        return JSONObject()
            .put("ssdp", JSONArray(found))
            .put("tv", JSONObject.NULL)
            .put("urls", JSONArray())
            .toString()
    }
}
