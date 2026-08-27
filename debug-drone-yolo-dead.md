# Debug Session: drone-yolo-dead
- **Status**: [OPEN]
- **Issue**: 无人机 RTMP 识别中的物体检测失效，摄像头识别正常
- **Debug Server**: 待启动
- **Log File**: .dbg/trae-debug-log-drone-yolo-dead.ndjson

## Reproduction Steps
1. 启动项目并登录系统。
2. 打开「无人机」页面，输入可用 RTMP 地址。
3. 点击「开始拉流」，观察无人机画面、WebSocket 状态和实时物体检测列表。
4. 对比「摄像头」页面的物体检测结果。

## Hypotheses & Verification
| ID | Hypothesis | Likelihood | Effort | Evidence |
|----|------------|------------|--------|----------|
| A | 无人机前端发送的 yolo_fps 或识别开关参数异常，导致 YOLO 未启用或检测间隔异常 | Medium | Low | Pending |
| B | 无人机 RTMP 拉流线程没有持续向 RealtimeEngine 提交有效帧 | High | Medium | Pending |
| C | 无人机专用 RealtimeEngine 的 YOLO 预热/推理线程报错或提前退出 | Medium | Medium | Pending |
| D | 无人机 WebSocket 已收到检测结果，但前端处理/渲染链路没有展示 | Medium | Low | Pending |

## Log Evidence
待添加运行时证据。

## Verification Conclusion
待完成运行前后对比。
