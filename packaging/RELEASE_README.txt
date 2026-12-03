AIPhotoManager Final / Stable - Windows x64
============================================================

启动方式
--------
1. 完整解压 ZIP，不要直接在压缩包内运行。
2. 将解压目录放在当前用户可写的位置。
3. 双击 AIPhotoManager.exe。

数据说明
--------
- 发布包不包含开发者的照片、数据库、分析缓存或搜索索引。
- photos、cache、backups、outputs 均位于程序目录。
- 原始照片和视频不会被安装程序或解压过程修改。
- OpenCLIP、InsightFace、YOLO 和超分所需模型随包提供。

Fursee 说明
-----------
Fursee 保持项目原有的独立运行环境设计。兽装识别需要本机已有：
- %USERPROFILE%\.conda\envs\fursee_test\python.exe
- Fursee 项目目录（默认 C:\Users\33466\Desktop\fursee，或设置 FURSEE_ROOT）

缺少 Fursee 环境时，基础照片管理、搜索、收藏、视频抽帧和超分仍可使用。
