# YOLO model selection notes

Current default model path:

```text
models/yolo11s.pt
```

The detector resolves models in this order:

1. `UAV_YOLO_MODEL` environment variable.
2. `config.yaml` `model.path`.
3. Local fallbacks: `models/yolo11s.pt`, `yolo11s.pt`, `yolov8s.pt`, `models/yolov8s.pt`, `yolov8x.pt`.

Quick benchmark command:

```bash
python -m recognition.benchmark_models --frames 30 --models models/yolo11s.pt yolov8s.pt --device auto --conf 0.15 --imgsz 640
```

Local CPU-only benchmark on `data/videos/test.mp4`:

| Model | Frames | Avg ms | FPS | Avg objects |
| --- | ---: | ---: | ---: | ---: |
| `models/yolo11s.pt` | 23 | 79.3 | 12.6 | 3.78 |
| `yolov8s.pt` | 23 | 79.6 | 12.6 | 0.00 |
| `yolov8x.pt` | 10 | 461.9 | 2.2 | 3.90 |

Decision:

- Use `yolo11s.pt` as the realtime default.
- Keep `yolov8s.pt` as a lightweight fallback.
- Keep `yolov8x.pt` only for offline comparison or high-accuracy non-realtime runs.
- Next road-specialized candidate should be a BDD100K-finetuned YOLO model, but it should be accepted only after the same benchmark plus visual QA on local UAV footage.
