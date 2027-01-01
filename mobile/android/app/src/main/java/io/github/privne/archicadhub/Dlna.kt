package io.github.privne.archicadhub

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import org.json.JSONArray
import org.json.JSONObject
import org.xmlpull.v1.XmlPullParser
import org.xmlpull.v1.XmlPullParserFactory
import java.io.StringReader
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URL

/**
 * DLNA: the phone tells the television «open this address and play it».
 *
 * Nobody types anything. The phone asks the room who is a media renderer (SSDP, the same
 * multicast every television already speaks), reads the television's description for its
 * AVTransport control address, and sends two SOAP commands: SetAVTransportURI and Play.
 * The television fetches the picture itself.
 *
 * Not every room passes multicast along (guest Wi-Fi, client isolation), so a silent room is
 * asked again - directly at the television's address when the person knows it, and otherwise at
 * every address of the phone's own network. Everything goes through the Wi-Fi network, even when
 * the phone reaches the Internet over mobile data.
 */
class Dlna(private val context: Context) {

    /** A television as the phone sees it: its name and where it takes commands. */
    data class Renderer(val name: String, val control: String)

    /** Asked for twice: renderers that ignore the narrow question still answer «everything». */
    private val searchTargets = listOf("urn:schemas-upnp-org:device:MediaRenderer:1", "ssdp:all")

    /** The Wi-Fi network the phone is on; its sockets go through it even when the phone reaches
     *  the Internet another way (a Wi-Fi without Internet, a VPN). */
    private var network: Network? = null

    /** Every renderer in the room, found by asking rather than by typing. */
    fun renderers(waitMs: Int = 3000, hint: String? = null): List<Renderer> {
        val tvs = scan(hint, waitMs).optJSONArray("tvs") ?: JSONArray()
        return (0 until tvs.length()).mapNotNull { index ->
            tvs.optJSONObject(index)?.let {
                Renderer(it.optString("name"), it.optString("control"))
            }
        }
    }

    /** The scan for the page: ``tvs`` found, ``how`` they were found, a ``note`` in words. */
    fun scan(hint: String?, waitMs: Int = 3000): JSONObject {
        val manager = context.applicationContext
            .getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        network = manager?.allNetworks?.firstOrNull { item ->
            manager.getNetworkCapabilities(item)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
        }
        val phone = network?.let { item ->
            manager?.getLinkProperties(item)?.linkAddresses?.map { it.address }
                ?.firstOrNull { it is Inet4Address && !it.isLinkLocalAddress }
        }
        val tvs = JSONArray()
        val answer = JSONObject().put("phone", phone?.hostAddress ?: "")
        if (network == null || phone == null) {
            return answer.put("tvs", tvs).put("how", "none")
                .put("note", "Телефон не в сети Wi-Fi: телевизор ищется только в сети Wi-Fi.")
        }
        val address = hint?.trim()?.takeIf { it.isNotEmpty() }?.let { parseAddress(it) }
        val lock = multicastLock()
        val locations = LinkedHashSet<String>()
        var how = "none"
        try {
            locations += ask(listOf(InetAddress.getByName("239.255.255.250")), waitMs)
            if (locations.isNotEmpty()) how = "multicast"
            if (locations.isEmpty() && address != null) {       // the address read off the television
                locations += ask(listOf(address), 1500)
                if (locations.isNotEmpty()) how = "direct"
            }
            if (locations.isEmpty()) {                          // every address of the phone's network
                locations += ask(subnet(phone), 1500)
                if (locations.isNotEmpty()) how = "sweep"
            }
        } finally {
            lock?.release()
        }
        locations.mapNotNull { describe(it) }.forEach { item ->
            tvs.put(JSONObject().put("name", item.name).put("control", item.control))
        }
        return answer.put("tvs", tvs).put("how", how)
            .put("note", note(how, phone, address, tvs.length()))
    }

    /** One question to each address, then everything that answers within ``waitMs``. */
    private fun ask(targets: List<InetAddress>, waitMs: Int): Set<String> {
        val found = LinkedHashSet<String>()
        val socket = DatagramSocket()
        try {
            network?.let { runCatching { it.bindSocket(socket) } }
            socket.soTimeout = 400
            socket.broadcast = true
            for (target in targets) {
                val host = if (target.isMulticastAddress) "239.255.255.250:1900" else target.hostAddress + ":1900"
                for (searchTarget in searchTargets) {
                    val question = ("M-SEARCH * HTTP/1.1\r\n" +
                        "HOST: " + (if (target.isMulticastAddress) "239.255.255.250:1900" else host) + "\r\n" +
                        "MAN: \"ssdp:discover\"\r\n" +
                        "MX: 2\r\n" +
                        "ST: $searchTarget\r\n\r\n").toByteArray()
                    runCatching { socket.send(DatagramPacket(question, question.size, target, 1900)) }
                }
            }
            val buffer = ByteArray(8192)
            val until = System.currentTimeMillis() + waitMs
            while (System.currentTimeMillis() < until) {
                val packet = DatagramPacket(buffer, buffer.size)
                try {
                    socket.receive(packet)
                } catch (timeout: SocketTimeoutException) {
                    continue
                }
                val answer = String(packet.data, 0, packet.length)
                Regex("(?im)^location:\\s*(.+?)\\s*$").find(answer)
                    ?.groupValues?.get(1)?.let { found += it }
            }
        } catch (error: Exception) {
            // No network behind the socket: an empty answer is the honest one.
        } finally {
            socket.close()
        }
        return found
    }

    /** The other 253 addresses of a home network: 192.168.31.x for a phone at 192.168.31.55. */
    private fun subnet(phone: InetAddress): List<InetAddress> {
        val bytes = phone.address
        val own = bytes[3].toInt() and 0xFF
        return (1..254).filter { it != own }.mapNotNull { last ->
            val candidate = bytes.clone().also { it[3] = last.toByte() }
            runCatching { InetAddress.getByAddress(candidate) }.getOrNull()
        }
    }

    private fun parseAddress(text: String): InetAddress? = runCatching {
        InetAddress.getByName(text.trim())
    }.getOrNull()?.takeIf { it is Inet4Address }

    /** What happened, in words the person can act on. */
    private fun note(how: String, phone: InetAddress, address: InetAddress?, count: Int): String {
        val room = phone.hostAddress.substringBeforeLast('.') + ".x"
        return when {
            count > 0 && how == "direct" ->
                "Найден по адресу ${address?.hostAddress}: групповой поиск в этой сети не работает " +
                    "(роутер не пропускает multicast). Адрес сохранён, следующий поиск будет быстрым."
            count > 0 && how == "sweep" ->
                "Найден перебором адресов сети $room: групповой поиск в этой сети не работает."
            count > 0 -> "Найдено по групповому запросу."
            address != null ->
                "Телевизор не ответил: ни по групповому запросу, ни по адресу ${address.hostAddress}, " +
                    "ни перебором сети $room. На телевизоре должен работать DLNA-приёмник: на Google TV " +
                    "его нет по умолчанию — поставьте из Google Play (например, AirScreen) и включите в " +
                    "нём DLNA. Проверьте также, что телефон и телевизор в одной сети, не в гостевой."
            else ->
                "Телевизор не ответил: ни по групповому запросу, ни перебором сети $room. На телевизоре " +
                    "должен работать DLNA-приёмник (на Google TV его нет по умолчанию — поставьте из " +
                    "Google Play, например AirScreen, и включите DLNA), а телефон и телевизор должны быть " +
                    "в одной сети, не в гостевой. Если адрес телевизора известен — впишите его ниже."
        }
    }

    /**
     * «Open this and play it». Renderers disagree about what a valid request is - some want
     * the metadata filled in, some refuse anything they cannot parse - so the phone tries the
     * plain request first and the described one second, and keeps every refusal it got.
     */
    fun push(control: String, url: String, mime: String, title: String): String {
        val complaints = mutableListOf<String>()
        val described = metadata(url, mime, title)
        val attempts = listOf(
            "<InstanceID>0</InstanceID><CurrentURI>${escape(url)}</CurrentURI>" +
                "<CurrentURIMetaData></CurrentURIMetaData>",
            "<InstanceID>0</InstanceID><CurrentURI>${escape(url)}</CurrentURI>" +
                "<CurrentURIMetaData>${escape(described)}</CurrentURIMetaData>",
        )
        for (attempt in attempts) {
            try {
                soap(control, "SetAVTransportURI", attempt)
                soap(control, "Play", "<InstanceID>0</InstanceID><Speed>1</Speed>")
                return "отправлено"
            } catch (error: Exception) {
                complaints += error.message ?: "телевизор не ответил"
            }
        }
        throw IllegalStateException(complaints.distinct().joinToString("; "))
    }

    // ------------------------------------------------------------------- discovery
    private fun describe(location: String): Renderer? = runCatching {
        val xml = fetch(location)
        val parser = XmlPullParserFactory.newInstance().apply {
            isNamespaceAware = true
        }.newPullParser()
        parser.setInput(StringReader(xml))

        var name = ""
        var serviceType = ""
        var control = ""
        var insideService = false
        var foundControl = ""
        var tag = ""

        var event = parser.eventType
        while (event != XmlPullParser.END_DOCUMENT) {
            when (event) {
                XmlPullParser.START_TAG -> {
                    tag = parser.name
                    if (tag == "service") insideService = true
                }
                XmlPullParser.TEXT -> {
                    val text = parser.text?.trim().orEmpty()
                    if (text.isEmpty()) {
                        // nothing to remember
                    } else if (tag == "friendlyName" && name.isEmpty()) {
                        name = text
                    } else if (insideService && tag == "serviceType") {
                        serviceType = text
                    } else if (insideService && tag == "controlURL") {
                        control = text
                    }
                }
                XmlPullParser.END_TAG -> {
                    if (parser.name == "service") {
                        if (serviceType.contains("AVTransport") && control.isNotEmpty()) {
                            foundControl = control
                        }
                        insideService = false
                        serviceType = ""
                        control = ""
                    }
                }
            }
            event = parser.next()
        }
        if (foundControl.isEmpty()) return@runCatching null
        Renderer(name.ifEmpty { "Телевизор" }, absolute(location, foundControl))
    }.getOrNull()

    private fun absolute(base: String, path: String): String {
        if (path.startsWith("http://") || path.startsWith("https://")) return path
        val root = URL(base)
        val prefix = if (path.startsWith("/")) "" else "/"
        return "${root.protocol}://${root.host}:${root.port}$prefix$path"
    }

    // ---------------------------------------------------------------------- soap
    private fun soap(control: String, action: String, body: String): String {
        val envelope = "<?xml version=\"1.0\" encoding=\"utf-8\"?>" +
            "<s:Envelope xmlns:s=\"http://schemas.xmlsoap.org/soap/envelope/\" " +
            "s:encodingStyle=\"http://schemas.xmlsoap.org/soap/encoding/\"><s:Body>" +
            "<u:$action xmlns:u=\"urn:schemas-upnp-org:service:AVTransport:1\">$body" +
            "</u:$action></s:Body></s:Envelope>"
        val connection = open(control)
        connection.requestMethod = "POST"
        connection.connectTimeout = 4000
        connection.readTimeout = 10000
        connection.doOutput = true
        connection.setRequestProperty("Content-Type", "text/xml; charset=\"utf-8\"")
        connection.setRequestProperty(
            "SOAPACTION", "\"urn:schemas-upnp-org:service:AVTransport:1#$action\"")
        connection.outputStream.use { it.write(envelope.toByteArray()) }
        val code = connection.responseCode
        val body = runCatching {
            (if (code in 200..299) connection.inputStream else connection.errorStream)
                ?.bufferedReader()?.use { it.readText() }
        }.getOrNull().orEmpty()
        if (code !in 200..299) {
            // A SOAP fault says why: the renderer's own words are worth more than «500».
            val number = Regex("<errorCode>(\\d+)</errorCode>").find(body)?.groupValues?.get(1)
            val reason = Regex("<errorDescription>([^<]*)</errorDescription>").find(body)
                ?.groupValues?.get(1)?.trim()
            throw IllegalStateException(buildString {
                append("телевизор ответил $code на $action")
                number?.let { append(" (UPnP $it)") }
                reason?.takeIf { it.isNotEmpty() }?.let { append(": $it") }
            })
        }
        return body
    }

    /** What the television is about to open: a name and a protocol, in DLNA's own words. */
    private fun metadata(url: String, mime: String, title: String): String {
        val picture = mime.startsWith("image")
        val kind = if (picture) "object.item.imageItem.photo" else "object.item.videoItem"
        // A profile name is what many renderers check before they agree to open anything.
        val profile = if (picture) "DLNA.ORG_PN=JPEG_LRG" else "DLNA.ORG_PN=MJPEG"
        return "<DIDL-Lite xmlns=\"urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/\" " +
            "xmlns:dc=\"http://purl.org/dc/elements/1.1/\" " +
            "xmlns:upnp=\"urn:schemas-upnp-org:metadata-1-0/upnp/\" " +
            "xmlns:dlna=\"urn:schemas-dlna-org:metadata-1-0/\">" +
            "<item id=\"0\" parentID=\"-1\" restricted=\"1\">" +
            "<dc:title>${escape(title)}</dc:title><upnp:class>$kind</upnp:class>" +
            "<res protocolInfo=\"http-get:*:$mime:$profile\">${escape(url)}</res>" +
            "</item></DIDL-Lite>"
    }

    /** The television's address, opened over the Wi-Fi network when there is one. */
    private fun open(address: String): HttpURLConnection =
        (network?.let { runCatching { it.openConnection(URL(address)) }.getOrNull() }
            ?: URL(address).openConnection()) as HttpURLConnection

    private fun fetch(address: String): String {
        val connection = open(address)
        connection.connectTimeout = 4000
        connection.readTimeout = 6000
        return connection.inputStream.bufferedReader().use { it.readText() }
    }

    private fun escape(text: String): String = text
        .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace("\"", "&quot;")

    /** Wi-Fi sleeps between multicast frames; the lock keeps the radio listening. */
    private fun multicastLock(): WifiManager.MulticastLock? = runCatching {
        (context.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager)
            ?.createMulticastLock("archicad-hub-dlna")
            ?.apply {
                setReferenceCounted(false)
                acquire()
            }
    }.getOrNull()

    /** The list the page shows: names and where each television takes its commands. */
    fun renderersJson(): String = (scan(null).optJSONArray("tvs") ?: JSONArray()).toString()
}
