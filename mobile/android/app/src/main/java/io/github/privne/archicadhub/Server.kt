package io.github.privne.archicadhub

import android.content.Context
import android.content.SharedPreferences
import java.net.HttpURLConnection
import java.net.URL

/**
 * The computer where Archicad, the MCP server and the AI client run.
 *
 * It may be far away - in another country, behind a static address - so the phone stores one
 * address and nothing else: the plan, the policy and the model all live on that machine. The
 * address may be a bare host (``archicad.example.com``), a host with a port, or a full ``https://`` URL
 * when a certificate is in front of the bridge.
 */
data class Server(val scheme: String, val host: String, val port: Int) {

    val base: String get() = "$scheme://$host:$port"

    /** The page the WebView opens: the whole phone client. */
    val mobileUrl: String get() = "$base/mobile"

    /** The address as a person would type it, for the settings screen. */
    val display: String get() = "$scheme://$host:$port"

    /** One request, so the settings screen can say «связь есть» before saving. */
    fun health(timeoutMs: Int = 8000): Boolean {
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
        private const val KEY_URL = "server_url"
        const val DEFAULT_PORT = 8766

        /** Parse what the user typed: a full URL, a host with a port, or just a host. */
        fun parse(text: String): Server? {
            var value = text.trim()
            if (value.isEmpty()) return null
            val scheme = when {
                value.startsWith("https://", ignoreCase = true) -> "https"
                value.startsWith("http://", ignoreCase = true) -> "http"
                else -> ""
            }
            if (scheme.isNotEmpty()) value = value.substringAfter("://")
            value = value.trimEnd('/').substringBefore('/')
            val hasPort = value.count { it == ':' } == 1 && value.substringAfter(':').all { it.isDigit() }
            val host = if (hasPort) value.substringBefore(':') else value
            val port = if (hasPort) value.substringAfter(':').toIntOrNull() ?: DEFAULT_PORT else DEFAULT_PORT
            if (host.isEmpty()) return null
            return Server(scheme.ifEmpty { "http" }, host, port)
        }

        fun load(context: Context): Server? {
            val prefs: SharedPreferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            return parse(prefs.getString(KEY_URL, "") ?: "")
        }

        fun save(context: Context, server: Server) {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_URL, server.display)
                .apply()
        }
    }
}
