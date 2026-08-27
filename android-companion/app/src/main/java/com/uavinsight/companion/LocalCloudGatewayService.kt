package com.uavinsight.companion

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URI
import java.nio.charset.StandardCharsets
import java.util.Collections
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * Stable loopback entry point for DJI Pilot 2.
 *
 * HTTP 127.0.0.1:18080 redirects Pilot's WebView to the currently discovered
 * workstation. MQTT 127.0.0.1:1883 is carried to the workstation broker over
 * an authenticated binary WebSocket on port 8000, so no fixed workstation IP
 * or LAN-visible Mosquitto listener is required.
 */
class LocalCloudGatewayService : Service() {
    private val executor = Executors.newCachedThreadPool()
    private val client = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(15, TimeUnit.SECONDS)
        .build()
    private val openSockets = Collections.synchronizedSet(mutableSetOf<Socket>())
    @Volatile private var running = false
    private var httpServer: ServerSocket? = null
    private var mqttServer: ServerSocket? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIFICATION_ID, buildNotification())
        startGateways()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_STICKY

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        running = false
        runCatching { httpServer?.close() }
        runCatching { mqttServer?.close() }
        synchronized(openSockets) {
            openSockets.forEach { socket -> runCatching { socket.close() } }
            openSockets.clear()
        }
        executor.shutdownNow()
        client.dispatcher.executorService.shutdownNow()
        super.onDestroy()
    }

    private fun startGateways() {
        if (running) return
        running = true
        executor.execute { acceptHttp() }
        executor.execute { acceptMqtt() }
    }

    private fun loopbackServer(port: Int): ServerSocket = ServerSocket().apply {
        reuseAddress = true
        bind(InetSocketAddress(InetAddress.getByName("127.0.0.1"), port))
    }

    private fun acceptHttp() {
        try {
            httpServer = loopbackServer(HTTP_PORT)
            while (running) {
                val socket = httpServer?.accept() ?: break
                openSockets.add(socket)
                executor.execute { handleHttp(socket) }
            }
        } catch (_: Exception) {
            if (running) stopSelf()
        }
    }

    private fun handleHttp(socket: Socket) {
        try {
            socket.soTimeout = 4000
            val reader = BufferedReader(InputStreamReader(socket.getInputStream(), StandardCharsets.ISO_8859_1))
            reader.readLine() ?: return
            while (true) {
                val line = reader.readLine() ?: break
                if (line.isEmpty()) break
            }

            val baseUrl = workstationBaseUrl()
            val output = socket.getOutputStream()
            if (baseUrl == null) {
                val body = """
                    <!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="2">
                    <title>UAV Insight</title><body style="font:16px sans-serif;padding:28px">
                    正在等待 UAV Insight 伴侣端发现电脑，请先返回伴侣端点击“一键开始作业”……</body>
                """.trimIndent().toByteArray(StandardCharsets.UTF_8)
                output.write(
                    ("HTTP/1.1 503 Service Unavailable\r\nContent-Type: text/html; charset=utf-8\r\n" +
                        "Cache-Control: no-store\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n")
                        .toByteArray(StandardCharsets.ISO_8859_1)
                )
                output.write(body)
            } else {
                val location = "$baseUrl/recognition/dji-cloud/pilot/?local_gateway=1"
                output.write(
                    ("HTTP/1.1 302 Found\r\nLocation: $location\r\nCache-Control: no-store\r\n" +
                        "Content-Length: 0\r\nConnection: close\r\n\r\n")
                        .toByteArray(StandardCharsets.ISO_8859_1)
                )
            }
            output.flush()
        } catch (_: Exception) {
        } finally {
            openSockets.remove(socket)
            runCatching { socket.close() }
        }
    }

    private fun acceptMqtt() {
        try {
            mqttServer = loopbackServer(MQTT_PORT)
            while (running) {
                val socket = mqttServer?.accept() ?: break
                openSockets.add(socket)
                executor.execute { tunnelMqtt(socket) }
            }
        } catch (_: Exception) {
            if (running) stopSelf()
        }
    }

    private fun tunnelMqtt(socket: Socket) {
        val baseUrl = workstationBaseUrl()
        val prefs = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val deviceId = prefs.getString("device_id", "").orEmpty()
        val token = prefs.getString("token", "").orEmpty()
        if (baseUrl == null || deviceId.isBlank() || token.isBlank()) {
            closeClient(socket)
            return
        }

        val wsBase = if (baseUrl.startsWith("https://")) {
            baseUrl.replaceFirst("https://", "wss://")
        } else {
            baseUrl.replaceFirst("http://", "ws://")
        }
        val wsUrl = "$wsBase/ws/device/mqtt-tunnel/?device_id=${encode(deviceId)}&token=${encode(token)}"
        val output = runCatching { socket.getOutputStream() }.getOrNull()
        if (output == null) {
            closeClient(socket)
            return
        }

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                executor.execute {
                    try {
                        val input = socket.getInputStream()
                        val buffer = ByteArray(64 * 1024)
                        while (running && !socket.isClosed) {
                            val count = input.read(buffer)
                            if (count < 0) break
                            if (count > 0 && !webSocket.send(buffer.toByteString(0, count))) break
                        }
                    } catch (_: Exception) {
                    } finally {
                        webSocket.close(1000, "MQTT client closed")
                        closeClient(socket)
                    }
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                try {
                    synchronized(output) {
                        output.write(bytes.toByteArray())
                        output.flush()
                    }
                } catch (_: Exception) {
                    webSocket.cancel()
                    closeClient(socket)
                }
            }

            override fun onFailure(webSocket: WebSocket, error: Throwable, response: Response?) {
                closeClient(socket)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                closeClient(socket)
            }
        }
        client.newWebSocket(Request.Builder().url(wsUrl).build(), listener)
    }

    private fun closeClient(socket: Socket) {
        openSockets.remove(socket)
        runCatching { socket.close() }
    }

    private fun workstationBaseUrl(): String? {
        val raw = getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString("base_url", "")
            .orEmpty()
            .trim()
            .trimEnd('/')
        return runCatching {
            val uri = URI(raw)
            if (uri.scheme !in setOf("http", "https") || uri.host.isNullOrBlank()) null
            else uri.toASCIIString().trimEnd('/')
        }.getOrNull()
    }

    private fun encode(value: String): String = java.net.URLEncoder.encode(value, "UTF-8")

    private fun buildNotification(): android.app.Notification {
        val manager = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "Pilot 2 本地云网关", NotificationManager.IMPORTANCE_LOW)
            )
        }
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return android.app.Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_upload_done)
            .setContentTitle("UAV Insight 本地云网关")
            .setContentText("Pilot 2 固定入口：127.0.0.1:$HTTP_PORT")
            .setContentIntent(pendingIntent)
            .setOngoing(true)
            .build()
    }

    companion object {
        const val FIXED_PLATFORM_URL = "http://127.0.0.1:18080/"
        private const val PREFS_NAME = "uav_companion"
        private const val HTTP_PORT = 18080
        private const val MQTT_PORT = 1883
        private const val CHANNEL_ID = "local_cloud_gateway"
        private const val NOTIFICATION_ID = 18080
    }
}
