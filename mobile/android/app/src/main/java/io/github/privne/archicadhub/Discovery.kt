package io.github.privne.archicadhub

import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException

/**
 * The TV on the same network.
 *
 * Two ways, because they fail differently: SSDP asks every MediaRenderer on the network to
 * introduce itself (the TV answers with its address), and the computer's own ARP table already
 * knows the TV from the work on `archicad_tv_status` — the phone asks the bridge for it.
 */
object Discovery {

    private const val SSDP_ADDRESS = "239.255.255.250"
    private const val SSDP_PORT = 1900
    private const val M_SEARCH = "M-SEARCH * HTTP/1.1\r\n" +
        "HOST: $SSDP_ADDRESS:$SSDP_PORT\r\n" +
        "MAN: \"ssdp:discover\"\r\n" +
        "MX: 2\r\n" +
        "ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n"

    /** Addresses of the devices that answered the M-SEARCH; empty when the network blocks multicast. */
    fun findTvs(timeoutMs: Long = 3000): List<String> {
        val found = linkedSetOf<String>()
        val socket = DatagramSocket()
        socket.soTimeout = 800
        return try {
            socket.broadcast = true
            val packet = DatagramPacket(
                M_SEARCH.toByteArray(),
                M_SEARCH.length,
                InetAddress.getByName(SSDP_ADDRESS),
                SSDP_PORT,
            )
            socket.send(packet)
            val buffer = ByteArray(4096)
            val deadline = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < deadline) {
                val answer = DatagramPacket(buffer, buffer.size)
                try {
                    socket.receive(answer)
                } catch (timeout: SocketTimeoutException) {
                    continue
                }
                val text = String(answer.data, 0, answer.length)
                Regex("(?im)^LOCATION:\\s*(.+)$").find(text)?.let {
                    found += it.groupValues[1].trim()
                }
            }
            found.toList()
        } catch (problem: Exception) {
            emptyList()
        } finally {
            socket.close()
        }
    }
}
