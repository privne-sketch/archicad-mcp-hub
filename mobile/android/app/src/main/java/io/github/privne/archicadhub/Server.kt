package io.github.privne.archicadhub

import android.content.Context
import android.content.SharedPreferences
import java.net.HttpURLConnection
import java.net.URL

/**
 * The computer where Archicad, the MCP server and the AI client run.
 *
 * The phone joins the same Wi-Fi and talks to the bridge on it; the address is typed once and
 * kept in the preferences. Nothing else is configured on the phone: the plan, the policy and the
 * model all live on the computer.
 */
data class Server(val host: String, val port: Int) {

    val base: String get() = "http://$host:$port"

    /** The page the WebView opens: the whole phone client. */
    val mobileUrl: String get() = "$base/mobile"

    /** One request, so the settings screen can say «связь есть» before saving. */
    fun health(timeoutMs: Int = 4000): Boolean {
        return runCatching {
            val connection = URL("$base/health").openConnection() as HttpURLConnection
            connection.connectTimeout = timeoutMs
            connection.readTimeout = timeoutMs
            connection.requestMethod = "GET"
            connection.responseCode in 200..299
        }.getOrDefault(false)
    }

    companion object {
        private const val PREFS = "archicad_hub"
        private const val KEY_HOST = "server_host"
        private const val KEY_PORT = "server_port"
        const val DEFAULT_PORT = 8766

        fun load(context: Context): Server? {
            val prefs: SharedPreferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            val host = prefs.getString(KEY_HOST, "")?.trim().orEmpty()
            val port = prefs.getInt(KEY_PORT, DEFAULT_PORT)
            return if (host.isEmpty()) null else Server(host, port)
        }

        fun save(context: Context, server: Server) {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_HOST, server.host.trim())
                .putInt(KEY_PORT, server.port)
                .apply()
        }
    }
}
