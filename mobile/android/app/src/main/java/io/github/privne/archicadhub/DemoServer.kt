package io.github.privne.archicadhub

import org.json.JSONArray
import org.json.JSONObject
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.atomic.AtomicInteger

/**
 * The television's test card, served by the phone itself.
 *
 * In demo mode there is no server to stream the Archicad desktop, so the phone becomes one for a
 * moment: it answers on `http://<phone>:8767/tv` with a black-and-gold card that says the room is
 * wired correctly - the television is in the right network and its browser reaches this phone.
 * The card is deliberately plain HTML: a television browser is older than the phone's WebView.
 */
class DemoServer(private val card: ByteArray = ByteArray(0)) {

    private var server: ServerSocket? = null

    /** How many times a browser asked for the card: the television saying «I am here». */
    private val hits = AtomicInteger(0)

    val running: Boolean get() = server?.isClosed == false

    /** The address to open on the television, and whether anything has opened it yet. */
    fun status(): String = JSONObject()
        .put("running", running)
        .put("url", url() ?: JSONObject.NULL)
        .put("addresses", JSONArray(addresses()))
        .put("hits", hits.get())
        .toString()

    /** Start listening and return the address to open on the television. */
    fun start(): String? {
        if (running) return url()
        val socket = runCatching { ServerSocket(PORT) }
            .recoverCatching { ServerSocket(0) }
            .getOrNull() ?: return null
        server = socket
        Thread {
            while (running) {
                val client = runCatching { socket.accept() }.getOrNull() ?: break
                Thread { serve(client) }.start()
            }
        }.start()
        return url()
    }

    fun stop() {
        runCatching { server?.close() }
        server = null
        hits.set(0)
    }

    private fun url(): String? {
        val host = phoneAddress() ?: return null
        return "http://$host:${server?.localPort ?: PORT}/tv"
    }

    private fun serve(client: Socket) {
        runCatching {
            client.use { socket ->
                socket.soTimeout = 3000
                val reader = socket.getInputStream().bufferedReader()
                val request = reader.readLine()?.split(" ") ?: return
                val method = request.getOrNull(0)?.uppercase() ?: "GET"
                val path = request.getOrNull(1)?.substringBefore('?') ?: "/"

                // A television is typed at with a remote: whatever was asked for, show the card.
                val (body, type) = when {
                    path == "/state" -> Pair(
                        """{"demo":true,"stream":true}""".toByteArray(),
                        "application/json; charset=utf-8",
                    )
                    path == "/frame.svg" -> Pair(SVG.toByteArray(), "image/svg+xml")
                    path == "/card.jpg" -> Pair(card, "image/jpeg")
                    path == "/favicon.ico" -> Pair(ByteArray(0), "image/x-icon")
                    else -> {
                        hits.incrementAndGet()
                        Pair(PAGE.toByteArray(), "text/html; charset=utf-8")
                    }
                }
                socket.getOutputStream().apply {
                    write(("HTTP/1.1 200 OK\r\nContent-Type: $type\r\n" +
                        "Content-Length: ${body.size}\r\nCache-Control: no-store\r\n" +
                        "Connection: close\r\n\r\n").toByteArray())
                    if (method != "HEAD") write(body)
                    flush()
                }
            }
        }
    }

    private companion object {
        const val PORT = 8767

        /** The phone's address on the room's Wi-Fi, so the television can be told where to look. */
        fun phoneAddress(): String? = addresses().firstOrNull()

        /**
         * Every address a television could reach, best first. A VPN on the phone also has an
         * address, and it is the one the television can never reach - so Wi-Fi wins, and a
         * tunnel is named what it is instead of being offered to the television.
         */
        fun addresses(): List<String> {
            val found = mutableListOf<Pair<Int, String>>()
            runCatching {
                NetworkInterface.getNetworkInterfaces().asSequence()
                    .filter { it.isUp && !it.isLoopback }
                    .forEach { network ->
                        val name = network.name.lowercase()
                        val rank = when {
                            name.startsWith("wlan") -> 0
                            name.startsWith("eth") -> 1
                            name.startsWith("tun") || name.startsWith("ppp") -> 9
                            else -> 5
                        }
                        network.inetAddresses.asSequence()
                            .filterIsInstance<Inet4Address>()
                            .filter { it.isSiteLocalAddress }
                            .forEach { item ->
                                val value = item.hostAddress ?: return@forEach
                                val subnet = when {
                                    value.startsWith("192.168.") -> 0
                                    value.startsWith("10.") -> 1
                                    else -> 2
                                }
                                found += (rank * 10 + subnet) to value
                            }
                    }
            }
            return found.sortedBy { it.first }.map { it.second }.distinct()
        }

        val PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Archicad Hub · тест</title>
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: radial-gradient(80% 60% at 50% 30%, #1a1710, #05060a 70%);
         color: #e9e6df; font: 34px/1.4 "Segoe UI", Roboto, Arial, sans-serif; }
  main { text-align: center; padding: 6vh 5vw; }
  h1 { margin: 0; font-size: 64px; letter-spacing: .18em; color: #d4af37; font-weight: 700; }
  h2 { margin: 24px 0 0; font-size: 40px; letter-spacing: .22em; color: #f0d78c; }
  p { color: #8b8f98; font-size: 30px; margin: 28px 0 0; }
  #clock { color: #e9e6df; font-variant-numeric: tabular-nums; }
</style></head>
<body><main>
  <h1>ARCHICAD HUB</h1>
  <h2>ТЕСТОВЫЙ СИГНАЛ</h2>
  <p>Телевизор в сети и видит телефон.<br>Демо-режим: сервер Archicad не подключён.</p>
  <p id="clock">—</p>
</main>
<script>
function tick() {
  document.getElementById('clock').textContent = new Date().toLocaleString('ru-RU');
}
tick(); setInterval(tick, 1000);
</script>
</body></html>"""

        val SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
  <rect width="1280" height="720" fill="#05060a"/>
  <rect x="40" y="40" width="1200" height="640" fill="none" stroke="#d4af37" stroke-width="2"/>
  <text x="640" y="330" fill="#d4af37" font-family="Arial" font-size="72" text-anchor="middle"
        letter-spacing="14">ARCHICAD HUB</text>
  <text x="640" y="410" fill="#f0d78c" font-family="Arial" font-size="44" text-anchor="middle"
        letter-spacing="10">ТЕСТОВЫЙ СИГНАЛ</text>
  <text x="640" y="480" fill="#8b8f98" font-family="Arial" font-size="28" text-anchor="middle">
    Демо-режим: сервер не подключён</text>
</svg>"""
    }
}
