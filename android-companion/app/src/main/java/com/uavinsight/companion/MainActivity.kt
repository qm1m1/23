package com.uavinsight.companion

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

private data class PilotLiveResult(
    val ok: Boolean,
    val message: String,
    val retryable: Boolean
)

class MainActivity : Activity() {
    private val client = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(6, TimeUnit.SECONDS)
        .build()
    private val liveClient = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(12, TimeUnit.SECONDS)
        .build()
    private val main = Handler(Looper.getMainLooper())
    private val prefs by lazy { getSharedPreferences("uav_companion", MODE_PRIVATE) }

    private lateinit var statusTitle: TextView
    private lateinit var statusDetail: TextView
    private lateinit var serverAddress: EditText
    private lateinit var pairingCode: EditText
    private lateinit var connectButton: Button
    private lateinit var disconnectButton: Button
    private lateinit var hotspotButton: Button
    private lateinit var hotspotInfo: TextView
    private lateinit var manualToggle: Button
    private var webSocket: WebSocket? = null
    private var userDisconnected = false
    private var activeBaseUrl = ""
    private var heartbeatStartedAt = 0L
    private var lastRttMs = -1L
    private var workflowStartedAt = 0L
    private var handledHotspotResultAt = 0L
    private var pilotWriteInFlight = false
    private var pilotWriteAttempts = 0

    private val hotspotResultReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            consumeHotspotResult()
        }
    }

    private val heartbeat = object : Runnable {
        override fun run() {
            val now = System.currentTimeMillis()
            heartbeatStartedAt = now
            val message = JSONObject().put("type", "heartbeat").put("client_time_epoch_ms", now)
            if (lastRttMs >= 0) message.put("rtt_ms", lastRttMs)
            webSocket?.send(message.toString())
            main.postDelayed(this, 2000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        val gatewayIntent = Intent(this, LocalCloudGatewayService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(gatewayIntent)
        else startService(gatewayIntent)
        statusTitle = findViewById(R.id.statusTitle)
        statusDetail = findViewById(R.id.statusDetail)
        serverAddress = findViewById(R.id.serverAddress)
        pairingCode = findViewById(R.id.pairingCode)
        connectButton = findViewById(R.id.connectButton)
        disconnectButton = findViewById(R.id.disconnectButton)
        hotspotButton = findViewById(R.id.hotspotButton)
        hotspotInfo = findViewById(R.id.hotspotInfo)
        manualToggle = findViewById(R.id.manualToggle)
        findViewById<TextView>(R.id.deviceInfo).text = "${Build.MANUFACTURER} ${Build.MODEL} · Android ${Build.VERSION.RELEASE}"

        serverAddress.setText(prefs.getString("base_url", ""))
        connectButton.text = "一键开始作业"
        connectButton.setOnClickListener { startOneTapWorkflow() }
        disconnectButton.setOnClickListener { disconnectByUser() }
        hotspotButton.visibility = View.GONE
        manualToggle.setOnClickListener {
            serverAddress.visibility = if (serverAddress.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            manualToggle.text = if (serverAddress.visibility == View.VISIBLE) "隐藏手动地址" else "自动搜索失败？手动输入地址"
        }
        hotspotInfo.text = "热点将在点击“一键开始作业”后自动开启"
        val filter = IntentFilter(HotspotAccessibilityService.ACTION_HOTSPOT_RESULT)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(hotspotResultReceiver, filter, RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            registerReceiver(hotspotResultReceiver, filter)
        }
        workflowStartedAt = prefs.getLong(KEY_WORKFLOW_STARTED_AT, 0L)
        main.post { consumeHotspotResult() }
        if (intent.getBooleanExtra(EXTRA_AUTOSTART, false)) {
            main.postDelayed({ startOneTapWorkflow() }, 300)
        }
    }

    private fun startOneTapWorkflow() {
        userDisconnected = false
        val manual = if (serverAddress.visibility == View.VISIBLE) normalizeBaseUrl(serverAddress.text.toString()) else ""
        if (manual.isNotEmpty()) {
            pairOrReconnect(manual)
            return
        }
        connectButton.isEnabled = false
        showState("正在准备", "正在自动开启固定系统热点……", false)
        workflowStartedAt = System.currentTimeMillis()
        prefs.edit().putLong(KEY_WORKFLOW_STARTED_AT, workflowStartedAt).apply()
        startConfiguredHotspot()
    }

    private fun startConfiguredHotspot() {
        val accepted = HotspotAccessibilityService.enableFixedHotspot()
        if (!accepted) {
            connectButton.isEnabled = true
            showState("热点控制未授权", "设备交付配置未完成，请联系技术人员重新执行一键部署。", false)
        }
    }

    private fun consumeHotspotResult() {
        val resultAt = prefs.getLong(HotspotAccessibilityService.KEY_RESULT_EPOCH, 0L)
        if (resultAt <= handledHotspotResultAt || resultAt < workflowStartedAt || workflowStartedAt == 0L) return
        handledHotspotResultAt = resultAt
        if (prefs.getBoolean(HotspotAccessibilityService.KEY_RESULT_SUCCESS, false)) {
            hotspotInfo.text = "固定热点已开启\n热点名称：DJI RC Pro Enterprise\n密码：88888888"
            waitForComputerAndDiscover()
        } else {
            connectButton.isEnabled = true
            showState(
                "热点开启失败",
                prefs.getString(HotspotAccessibilityService.KEY_RESULT_DETAIL, "系统热点控制失败。")
                    ?: "系统热点控制失败。",
                false
            )
        }
    }

    private fun waitForComputerAndDiscover() {
        showState("等待工作站", "热点已开启，正在等待电脑或安卓计算设备自动加入……", false)
        main.postDelayed({ discoverServer(10) }, 1200)
    }

    private fun discoverServer(attemptsLeft: Int = 1) {
        showState("正在连接", "正在自动查找 UAV Insight 工作站……", false)
        connectButton.isEnabled = false
        Thread {
            try {
                // Upgrade older installations safely: verify the previously
                // authenticated address first, then persist its stable UUID.
                val savedUrl = prefs.getString("base_url", "").orEmpty()
                val savedToken = prefs.getString("token", "").orEmpty()
                val boundId = prefs.getString("server_id", "").orEmpty()
                if (savedToken.isNotEmpty() && boundId.isEmpty() && savedUrl.isNotEmpty() && probeServerIdentity(savedUrl) != null) {
                    main.post { serverAddress.setText(savedUrl); pairOrReconnect(savedUrl) }
                    return@Thread
                }
                // Always prefer the RC Pro system hotspot. The controller can
                // keep an upstream WLAN connection at the same time; UDP then
                // follows that unrelated route and advertises the wrong PC IP.
                scanHotspotSubnet()?.let { hotspotUrl ->
                    main.post { serverAddress.setText(hotspotUrl); pairOrReconnect(hotspotUrl) }
                    return@Thread
                }
                DatagramSocket().use { socket ->
                    socket.broadcast = true
                    socket.soTimeout = 3000
                    val request = "UAV_INSIGHT_DISCOVER_V1".toByteArray()
                    socket.send(DatagramPacket(request, request.size, InetAddress.getByName("255.255.255.255"), 47777))
                    val buffer = ByteArray(2048)
                    val response = DatagramPacket(buffer, buffer.size)
                    socket.receive(response)
                    val payload = JSONObject(String(response.data, 0, response.length))
                    val url = normalizeBaseUrl(payload.getString("base_url"))
                    main.post { serverAddress.setText(url); pairOrReconnect(url) }
                }
            } catch (_: SocketTimeoutException) {
                val scannedUrl = scanHotspotSubnet()
                main.post {
                    if (scannedUrl != null) {
                        serverAddress.setText(scannedUrl)
                        pairOrReconnect(scannedUrl)
                    } else if (attemptsLeft > 1 && !userDisconnected) {
                        showState("等待工作站", "电脑正在加入热点，将自动继续尝试……", false)
                        main.postDelayed({ discoverServer(attemptsLeft - 1) }, 800)
                    } else searchFailed("没有找到工作站。请确认电脑端已经点击启动；仍失败时可使用下方手动地址。")
                }
            } catch (error: Exception) {
                main.post { searchFailed("搜索失败：${error.message ?: "网络不可用"}") }
            }
        }.start()
    }

    private fun scanHotspotSubnet(): String? {
        val candidates = (1..254).map { host -> "192.168.43.$host" }
        val boundServerId = prefs.getString("server_id", "").orEmpty()

        val found = AtomicReference<String?>(null)
        val latch = CountDownLatch(candidates.size)
        val workers = Executors.newFixedThreadPool(40)
        candidates.forEach { address ->
            workers.execute {
                try {
                    if (found.get() == null) {
                        val baseUrl = "http://$address:8000"
                        val serverId = probeServerIdentity(baseUrl)
                        if (serverId != null && (boundServerId.isEmpty() || serverId == boundServerId)) {
                            found.compareAndSet(null, baseUrl)
                        }
                    }
                } catch (_: IOException) {
                    // Most addresses are expected to be unused.
                } finally {
                    latch.countDown()
                }
            }
        }
        latch.await(4, TimeUnit.SECONDS)
        workers.shutdownNow()
        return found.get()
    }

    private fun searchFailed(message: String) {
        connectButton.isEnabled = true
        showState("未找到工作站", message, false)
    }

    private fun pairOrReconnect(baseUrl: String) {
        showState("正在核对工作站", "正在验证 $baseUrl 的唯一身份……", false)
        connectButton.isEnabled = false
        val request = Request.Builder().url("$baseUrl/recognition/api/device/discovery/").get().build()
        client.newCall(request).enqueue(object : Callback {
            override fun onFailure(call: Call, error: IOException) {
                main.post { connectButton.isEnabled = true; showState("连接失败", "无法验证工作站：${error.message}", false) }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val text = it.body?.string().orEmpty()
                    val data = runCatching { JSONObject(text) }.getOrNull()
                    val serverId = data?.optString("server_id").orEmpty()
                    if (!it.isSuccessful || serverId.isBlank()) {
                        main.post { connectButton.isEnabled = true; showState("连接失败", "目标不是兼容的 UAV Insight 工作站", false) }
                        return
                    }
                    val boundId = prefs.getString("server_id", "").orEmpty()
                    val savedUrl = prefs.getString("base_url", "").orEmpty()
                    val token = prefs.getString("token", "").orEmpty()
                    if (boundId.isNotEmpty() && boundId != serverId) {
                        main.post {
                            connectButton.isEnabled = true
                            showState("已阻止串机", "发现了另一台工作站（${serverId.take(8)}），本遥控器仍绑定原工作站。", false)
                        }
                        return
                    }
                    if (token.isNotEmpty() && (boundId == serverId || (boundId.isEmpty() && savedUrl == baseUrl))) {
                        prefs.edit().putString("server_id", serverId).putString("base_url", baseUrl).apply()
                        main.post { connectSaved(baseUrl) }
                    } else {
                        main.post { pair(baseUrl, serverId) }
                    }
                }
            }
        })
    }

    private fun probeServerIdentity(baseUrl: String): String? {
        return try {
            val request = Request.Builder().url("$baseUrl/recognition/api/device/discovery/").get().build()
            client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) return null
                val data = JSONObject(response.body?.string().orEmpty())
                if (data.optString("service") != "uav-insight") null else data.optString("server_id").ifBlank { null }
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun pair(baseUrl: String, serverId: String) {
        showState("正在配对", "已找到 $baseUrl，正在建立安全连接……", false)
        connectButton.isEnabled = false
        val body = JSONObject()
            .put("name", Build.MODEL.ifBlank { "大疆遥控器" })
            .put("controller_model", "${Build.MANUFACTURER} ${Build.MODEL}".trim())
            .put("platform", "android-${Build.VERSION.RELEASE}")
            .put("pairing_code", pairingCode.text.toString().trim())
            .put("expected_server_id", serverId)
            .toString()
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val request = Request.Builder().url("$baseUrl/recognition/api/device/pair/").post(body).build()
        client.newCall(request).enqueue(object : Callback {
            override fun onFailure(call: Call, error: IOException) {
                main.post {
                    connectButton.isEnabled = true
                    showState("配对失败", "无法访问电脑：${error.message}", false)
                }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val text = it.body?.string().orEmpty()
                    if (!it.isSuccessful) {
                        main.post { connectButton.isEnabled = true; showState("配对失败", "工作站返回 ${it.code}：$text", false) }
                        return
                    }
                    val data = JSONObject(text)
                    val returnedServerId = data.optString("server_id")
                    if (returnedServerId != serverId) {
                        main.post { connectButton.isEnabled = true; showState("配对失败", "工作站身份在配对期间发生变化", false) }
                        return
                    }
                    prefs.edit()
                        .putString("base_url", baseUrl)
                        .putString("server_id", serverId)
                        .putString("device_id", data.getString("device_id"))
                        .putString("token", data.getString("token"))
                        .apply()
                    main.post { pairingCode.setText(""); connectSaved(baseUrl) }
                }
            }
        })
    }

    private fun connectSaved(baseUrl: String) {
        activeBaseUrl = normalizeBaseUrl(baseUrl)
        pilotWriteInFlight = false
        pilotWriteAttempts = 0
        serverAddress.setText(activeBaseUrl)
        connectButton.isEnabled = false
        showState("正在连接", "正在连接 $activeBaseUrl……", false)
        val deviceId = prefs.getString("device_id", "").orEmpty()
        val token = prefs.getString("token", "").orEmpty()
        val wsBase = if (activeBaseUrl.startsWith("https://")) activeBaseUrl.replaceFirst("https://", "wss://") else activeBaseUrl.replaceFirst("http://", "ws://")
        val url = "$wsBase/ws/device/companion/?device_id=${java.net.URLEncoder.encode(deviceId, "UTF-8")}&token=${java.net.URLEncoder.encode(token, "UTF-8")}"
        webSocket?.cancel()
        webSocket = client.newWebSocket(Request.Builder().url(url).build(), socketListener)
    }

    private val socketListener = object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            main.post {
                connectButton.isEnabled = true
                disconnectButton.visibility = View.VISIBLE
                showState("已连接", "$activeBaseUrl\nPilot 2 固定云平台：${LocalCloudGatewayService.FIXED_PLATFORM_URL}\n电脑端与遥控器端状态已同步", true)
                requestPilot2LiveStart()
                main.removeCallbacks(heartbeat)
                main.post(heartbeat)
            }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            val event = runCatching { JSONObject(text) }.getOrNull() ?: return
            if (event.optString("type") == "heartbeat_ack") {
                val rtt = (System.currentTimeMillis() - event.optLong("client_time_epoch_ms", heartbeatStartedAt)).coerceAtLeast(0)
                lastRttMs = rtt
                main.post { statusDetail.text = "$activeBaseUrl\nPilot 2 固定云平台：${LocalCloudGatewayService.FIXED_PLATFORM_URL}\n网络往返延迟：${rtt} ms\n电脑端与遥控器端状态已同步" }
            }
        }

        override fun onFailure(webSocket: WebSocket, error: Throwable, response: Response?) {
            connectionLost(error.message ?: "连接中断")
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            connectionLost(reason.ifBlank { "连接已关闭" })
        }
    }

    private fun connectionLost(reason: String) = main.post {
        main.removeCallbacks(heartbeat)
        disconnectButton.visibility = View.GONE
        connectButton.isEnabled = true
        if (userDisconnected) {
            showState("已断开", "点击一键连接可重新连接工作站。", false)
        } else {
            showState("连接中断", "$reason\n3 秒后自动重连……", false)
            main.postDelayed({ if (!userDisconnected) discoverServer(5) }, 3000)
        }
    }

    private fun requestPilot2LiveStart() {
        if (pilotWriteInFlight || activeBaseUrl.isBlank()) return
        pilotWriteInFlight = true
        pilotWriteAttempts = 0
        statusDetail.text = "$activeBaseUrl\n正在通过 DJI Cloud API 写入 Pilot 2 推流地址……"
        // Arm the server-side orchestrator instead of doing only eight local
        // HTTP retries.  It keeps waiting for Pilot 2's gateway/video_id and
        // starts the browser playback as soon as the command is acknowledged.
        performPilot2LiveCommand("arm", allowRetry = false)
    }

    private fun requestPilot2LiveStop() {
        if (activeBaseUrl.isBlank()) return
        performPilot2LiveCommand("stop", allowRetry = false)
    }

    private fun performPilot2LiveCommand(action: String, allowRetry: Boolean) {
        val baseUrl = activeBaseUrl
        val deviceId = prefs.getString("device_id", "").orEmpty()
        val token = prefs.getString("token", "").orEmpty()
        if (baseUrl.isBlank() || deviceId.isBlank() || token.isBlank()) {
            pilotWriteInFlight = false
            return
        }

        Thread {
            val result = executePilot2LiveCommand(baseUrl, deviceId, token, action)
            main.post { handlePilot2LiveResult(action, result, allowRetry) }
        }.start()
    }

    private fun executePilot2LiveCommand(
        baseUrl: String,
        deviceId: String,
        token: String,
        action: String
    ): PilotLiveResult {
        val body = JSONObject().put("action", action).toString()
            .toRequestBody("application/json; charset=utf-8".toMediaType())
        val request = Request.Builder()
            .url("$baseUrl/recognition/api/dji-cloud/live/")
            .addHeader("Authorization", "Bearer $token")
            .addHeader("X-Device-Id", deviceId)
            .post(body)
            .build()

        return try {
            liveClient.newCall(request).execute().use { response ->
                val text = response.body?.string().orEmpty()
                val parsed = runCatching { JSONObject(text) }.getOrNull()
                if (response.isSuccessful) {
                    PilotLiveResult(
                        ok = parsed?.optBoolean("ok", true) != false,
                        message = parsed?.optString("message") ?: "DJI Pilot 2 已接收指令",
                        retryable = false
                    )
                } else {
                    val message = parsed?.optString("error")
                        ?: parsed?.optString("message")
                        ?: text.ifBlank { "请求失败（${response.code}）" }
                    PilotLiveResult(
                        ok = false,
                        message = message,
                        retryable = response.code == 409 || response.code >= 500
                    )
                }
            }
        } catch (error: IOException) {
            PilotLiveResult(
                ok = false,
                message = error.message ?: "网络不可用",
                retryable = true
            )
        }
    }

    private fun handlePilot2LiveResult(action: String, result: PilotLiveResult, allowRetry: Boolean) {
        if (userDisconnected && (action == "start" || action == "arm")) {
            pilotWriteInFlight = false
            return
        }
        if (result.ok) {
            pilotWriteInFlight = false
            pilotWriteAttempts = 0
            if (action == "start" || action == "arm") {
                statusDetail.text = "$activeBaseUrl\n${result.message}\n系统将自动接收并显示图传"
            }
            return
        }

        val retryable = allowRetry && result.retryable && !userDisconnected &&
            webSocket != null && pilotWriteAttempts < 8
        if (retryable) {
            pilotWriteAttempts += 1
            statusDetail.text = "$activeBaseUrl\n${result.message}\n将自动重试（${pilotWriteAttempts}/8）"
            main.postDelayed({
                if (!userDisconnected && webSocket != null) {
                    performPilot2LiveCommand(action, allowRetry = true)
                }
            }, 3000)
        } else {
            pilotWriteInFlight = false
            if (action == "start" || action == "arm") {
                statusDetail.text = "$activeBaseUrl\nPilot 2 推流写入未完成：${result.message}"
            }
        }
    }

    private fun disconnectByUser() {
        userDisconnected = true
        main.removeCallbacks(heartbeat)
        requestPilot2LiveStop()
        webSocket?.close(1000, "用户断开")
        webSocket = null
        disconnectButton.visibility = View.GONE
        connectButton.isEnabled = true
        showState("已断开", "已保留配对信息，下次可以直接连接。", false)
    }

    private fun showState(title: String, detail: String, online: Boolean) {
        statusTitle.text = title
        statusTitle.setTextColor(Color.parseColor(if (online) "#18864B" else "#69716B"))
        statusDetail.text = detail
        connectButton.text = "一键开始作业"
    }

    private fun normalizeBaseUrl(value: String): String {
        val trimmed = value.trim().trimEnd('/')
        if (trimmed.isEmpty()) return ""
        return if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) trimmed else "http://$trimmed"
    }

    override fun onDestroy() {
        userDisconnected = true
        main.removeCallbacksAndMessages(null)
        requestPilot2LiveStop()
        webSocket?.close(1000, "应用退出")
        runCatching { unregisterReceiver(hotspotResultReceiver) }
        super.onDestroy()
    }

    companion object {
        const val EXTRA_AUTOSTART = "uav_insight_autostart"
        private const val KEY_WORKFLOW_STARTED_AT = "hotspot_workflow_started_at"
    }
}
