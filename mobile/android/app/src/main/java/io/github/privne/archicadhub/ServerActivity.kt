package io.github.privne.archicadhub

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * «Where is the computer?» - typed once, then remembered.
 *
 * The screen asks for the address of the computer with Archicad and checks it against the
 * bridge's `/health` before saving, so a typo does not turn into a silent dark screen. The TV is
 * looked for from two sides: SSDP from the phone and the computer's own ARP table through
 * `/mobile/discovery`.
 */
class ServerActivity : Activity() {

    private lateinit var host: EditText
    private lateinit var port: EditText
    private lateinit var status: TextView
    private lateinit var tvList: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = getString(R.string.server_title)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 32, 32, 32)
        }
        root.addView(label("Компьютер с Archicad (IP в сети)"))
        host = EditText(this).apply {
            hint = "192.168.1.10"
            inputType = InputType.TYPE_CLASS_TEXT
        }
        root.addView(host)
        root.addView(label("Порт моста"))
        port = EditText(this).apply {
            hint = Server.DEFAULT_PORT.toString()
            inputType = InputType.TYPE_CLASS_NUMBER
        }
        root.addView(port)
        Server.load(this)?.let { saved ->
            host.setText(saved.host)
            port.setText(saved.port.toString())
        }
        if (port.text.isNullOrBlank()) port.setText(Server.DEFAULT_PORT.toString())

        status = label("")
        root.addView(status)

        root.addView(button("Проверить связь") { checkServer() })
        root.addView(button("Найти телевизор") { findTv() })
        tvList = label("")
        root.addView(tvList)
        root.addView(button("Сохранить и открыть") { save() })

        setContentView(ScrollView(this).apply { addView(root) })
    }

    private fun server(): Server = Server(
        host.text.toString().trim(),
        port.text.toString().trim().toIntOrNull() ?: Server.DEFAULT_PORT,
    )

    private fun checkServer() {
        val target = server()
        status.text = "Проверяю ${target.base} …"
        Thread {
            val ok = target.health()
            runOnUiThread {
                status.text = if (ok) {
                    "Связь есть: ${target.mobileUrl}"
                } else {
                    "Компьютер не отвечает. Запущен ли мост (archicad-hub tv) и тот ли адрес?"
                }
            }
        }.start()
    }

    /** The TV from two sides: SSDP from this phone, the ARP table from the computer. */
    private fun findTv() {
        val target = server()
        tvList.text = "Ищу телевизор в сети…"
        Thread {
            val ssdp = Discovery.findTvs()
            val fromBridge = runCatching { discoveryJson(target) }.getOrNull()
            runOnUiThread {
                val lines = mutableListOf<String>()
                lines += if (ssdp.isNotEmpty()) {
                    "SSDP (с телефона): " + ssdp.joinToString(", ")
                } else {
                    "SSDP: телевизор не ответил (сеть может блокировать multicast)."
                }
                if (fromBridge != null) {
                    val tv = fromBridge.optJSONObject("tv")
                    lines += if (tv != null) {
                        "ARP (с компьютера): ${tv.optString("ip")} ${tv.optString("mac")}"
                    } else {
                        "ARP: телевизор не найден, кандидатов " +
                            (fromBridge.optJSONArray("candidates")?.length() ?: 0)
                    }
                    fromBridge.optJSONArray("urls")?.let { urls ->
                        for (index in 0 until urls.length()) {
                            lines += "На телевизоре открыть: ${urls.optString(index)}"
                        }
                    }
                } else {
                    lines += "ARP: мост не ответил на /mobile/discovery."
                }
                tvList.text = lines.joinToString("\n")
            }
        }.start()
    }

    private fun discoveryJson(server: Server): JSONObject? {
        val connection = URL("${server.base}/mobile/discovery")
            .openConnection() as HttpURLConnection
        connection.connectTimeout = 4000
        connection.readTimeout = 6000
        return connection.inputStream.bufferedReader().use { reader -> JSONObject(reader.readText()) }
    }

    private fun save() {
        val target = server()
        if (target.host.isEmpty()) {
            status.text = "Введите адрес компьютера."
            return
        }
        Server.save(this, target)
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    private fun label(text: String) = TextView(this).apply {
        this.text = text
        textSize = 16f
        setPadding(0, 16, 0, 8)
    }

    private fun button(text: String, onClick: () -> Unit) = Button(this).apply {
        this.text = text
        setOnClickListener { onClick() }
    }
}
