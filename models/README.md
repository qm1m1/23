# Local model assets

此目录只存放本地推理资产，模型权重不进入 Git。

默认 YOLO 路径为 `models/yolo11s.pt`，也可设置环境变量 `UAV_YOLO_MODEL`。OCR 模型可按所用运行时放入对应子目录。请在部署流水线或启动脚本中下载并校验模型，而不是将大文件提交到源码仓库。
