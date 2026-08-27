package com.uavinsight.companion

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.graphics.Path
import android.os.Handler
import android.os.Looper
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo

class HotspotAccessibilityService : AccessibilityService() {
    private val main = Handler(Looper.getMainLooper())
    private var requestActive = false

    override fun onServiceConnected() {
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) = Unit

    override fun onInterrupt() = Unit

    override fun onDestroy() {
        if (instance === this) instance = null
        finish(false, "固定热点控制服务已停止，请联系技术人员重新部署。")
        super.onDestroy()
    }

    private fun beginEnable() {
        requestActive = true
        if (!performGlobalAction(GLOBAL_ACTION_QUICK_SETTINGS)) {
            finish(false, "无法打开系统快捷面板。")
            return
        }
        main.postDelayed({ findAndEnableHotspot(0) }, 900)
    }

    private fun findAndEnableHotspot(page: Int) {
        val tile = findHotspotTile()
        if (tile != null) {
            val clickable = clickableAncestor(tile)
            if (clickable == null) {
                closePanelAndFinish(false, "已找到热点开关，但系统拒绝自动操作。")
                return
            }
            if (clickable.isCheckable && clickable.isChecked) {
                closePanelAndFinish(true, "固定热点已经开启。")
                return
            }
            if (!clickable.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                closePanelAndFinish(false, "系统热点开关点击失败。")
                return
            }
            main.postDelayed({ closePanelAndFinish(true, "固定热点已开启。") }, 1600)
            return
        }

        if (page >= 2) {
            closePanelAndFinish(false, "没有在系统快捷面板中找到“热点”开关。")
            return
        }
        swipeQuickSettingsToNextPage {
            main.postDelayed({ findAndEnableHotspot(page + 1) }, 1200)
        }
    }

    private fun findHotspotTile(): AccessibilityNodeInfo? {
        val roots = buildList {
            rootInActiveWindow?.let(::add)
            addAll(windows.mapNotNull { it.root })
        }.filter { it.packageName?.toString() == "com.android.systemui" }
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        roots.forEach(queue::addLast)
        while (queue.isNotEmpty()) {
            val node = queue.removeFirst()
            val label = "${node.text?.toString().orEmpty()} ${node.contentDescription?.toString().orEmpty()}".trim()
            if (label.contains("热点", ignoreCase = true) || label.contains("hotspot", ignoreCase = true)) {
                return node
            }
            for (index in 0 until node.childCount) node.getChild(index)?.let(queue::addLast)
        }
        return null
    }

    private fun clickableAncestor(source: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        var node: AccessibilityNodeInfo? = source
        repeat(6) {
            if (node?.isClickable == true) return node
            node = node?.parent
        }
        return null
    }

    private fun swipeQuickSettingsToNextPage(done: () -> Unit) {
        val width = resources.displayMetrics.widthPixels.toFloat()
        val height = resources.displayMetrics.heightPixels.toFloat()
        val path = Path().apply {
            moveTo(width * 0.91f, height * 0.48f)
            lineTo(width * 0.57f, height * 0.48f)
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, 450))
            .build()
        dispatchGesture(gesture, object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) = done()
            override fun onCancelled(gestureDescription: GestureDescription?) =
                closePanelAndFinish(false, "无法切换系统快捷开关页面。")
        }, main)
    }

    private fun closePanelAndFinish(success: Boolean, detail: String) {
        performGlobalAction(GLOBAL_ACTION_BACK)
        main.postDelayed({ finish(success, detail) }, 250)
    }

    private fun finish(success: Boolean, detail: String) {
        if (!requestActive) return
        requestActive = false
        val epoch = System.currentTimeMillis()
        getSharedPreferences(PREFS_NAME, MODE_PRIVATE).edit()
            .putLong(KEY_RESULT_EPOCH, epoch)
            .putBoolean(KEY_RESULT_SUCCESS, success)
            .putString(KEY_RESULT_DETAIL, detail)
            .apply()
        sendBroadcast(
            Intent(ACTION_HOTSPOT_RESULT)
                .setPackage(packageName)
                .putExtra(KEY_RESULT_EPOCH, epoch)
        )
    }

    companion object {
        @Volatile
        private var instance: HotspotAccessibilityService? = null

        const val ACTION_HOTSPOT_RESULT = "com.uavinsight.companion.HOTSPOT_RESULT"
        const val PREFS_NAME = "uav_companion"
        const val KEY_RESULT_EPOCH = "hotspot_result_epoch"
        const val KEY_RESULT_SUCCESS = "hotspot_result_success"
        const val KEY_RESULT_DETAIL = "hotspot_result_detail"

        fun enableFixedHotspot(): Boolean {
            val service = instance ?: return false
            service.main.post { service.beginEnable() }
            return true
        }
    }
}
