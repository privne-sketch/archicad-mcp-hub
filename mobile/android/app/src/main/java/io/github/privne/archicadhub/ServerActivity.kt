package io.github.privne.archicadhub

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.text.InputType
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
 * The address may be a static IP in another country, a domain with a certificate, or a host on
 * the room's own network; the screen accepts all three, checks the bridge's `/health` before
 * saving and says plainly when nothing answers. The TV is looked for from the phone itself (SSDP)
 * and through the bridge, so the address it prints is one the television can open too.
 */
class ServerActivity : Activity() {

    private lateinit var address: EditText
    private lateinit var status: TextView
    private lateinit var tvList: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = getString(R.string.server_title)

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 32, 32, 32)
        }
        root.addView(label("Компьютер с Archicad — адрес моста"))
        address = EditText(this).apply {
            hint = "203.0.113.10  ·  archicad.example.com  ·  https://…:8766"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        root.addView(address)
        Server.load(this)?.let { saved -> address.setText(saved.display) }

        status = label("")
        root.addView(status)

        root.addView(button("Проверить связь") { checkServer() })
        root.addView(button("Найти телевизор") { findTv() })
        tvList = label("")
        root.addView(tvList)
        root.addView(button("Сохранить и открыть") { save() })
        root.addView(button("Демо без сервера") { demo() })

        setContentView(ScrollView(this).apply { addView(root) })
    }

    /** Open the application without a computer: the bundled page answers everything itself. */
    private fun demo() {
        startActivity(Intent(this, MainActivity::class.java).putExtra("demo", true))
    }

    private fun server(): Server? = Server.parse(address.text.toString())

    private fun checkServer() {
        val target = server()
        if (target == null) {
            status.text = "Введите адрес: IP, домен или полный URL с портом."
            return
        }
        status.text = "Проверяю ${target.base} …"
        Thread {
            val ok = target.health()
            runOnUiThread {
                status.text = if (ok) {
                    "Связь есть: ${target.mobileUrl}"
                } else {
                    "Компьютер не отвечает. Проверьте адрес, порт ${target.port} и то, что мост " +
                        "запущен (ARCHICAD_MCP_BRIDGE=auto или archicad-hub mobile)."
                }
            }
        }.start()
    }

    /** The TV from two sides: SSDP from this phone, the bridge's own answer for the TV page. */
    private fun findTv() {
        val target = server()
        if (target == null) {
            tvList.text = "Сначала введите адрес компьютера."
            return
        }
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
                        "ARP (у моста): ${tv.optString("ip")} ${tv.optString("mac")}"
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
                    lines += "Мост не ответил на /mobile/discovery."
                }
                tvList.text = lines.joinToString("\n")
            }
        }.start()
    }

    private fun discoveryJson(server: Server): JSONObject? {
        val connection = URL("${server.base}/mobile/discovery")
            .openConnection() as HttpURLConnection
        connection.connectTimeout = 8000
        connection.readTimeout = 12000
        return connection.inputStream.bufferedReader().use { reader -> JSONObject(reader.readText()) }
    }

    private fun save() {
        val target = server()
        if (target == null) {
            status.text = "Введите адрес: IP, домен или полный URL с портом."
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
