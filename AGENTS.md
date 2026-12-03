# AIPhotoManager 项目记忆（AI 会话维护）

> 规则：每次创建 / 修改 / 删除文件后立即更新本文件；新会话开始先核对索引与实际文件，不一致就补全。

## 一、仓库与远端

| 项 | 值 |
|---|---|
| 本地路径 | `C:\Users\33466\Desktop\同步\AIPhotoManager` |
| 远端 | `git@github.com:ysc114/AIPhotoManager.git`（分支 `main`） |
| 当前远端 HEAD | `8b381f7`（2026-10-07 推送） |
| ⚠️ 位置风险 | 仓库位于**百度网盘同步目录**内，`.git` 会被网盘上传流程改名（见下） |

## 二、2026-10-07 上传前抢修记录

| 事项 | 详情 |
|---|---|
| 故障 | `.git` 与工作区出现 **578 个** `*.baiduyun.uploading.cfg`（网盘加密容器，非 Git 对象）；其中 `refs/heads/main.baiduyun.uploading.cfg` 触发 `fatal: bad object`，导致 fetch/push 失败 |
| 处置 | 578 个标记文件全部移出仓库 → 备份于 `C:\Users\33466\Desktop\baiduyun-git-markers-backup\20261007-204943\`（保留相对路径结构，可回滚；578 文件 / 0.26 MB） |
| 验证 | `git fsck` exit=0（仅 110 dangling blob，无 missing/broken）；`git fetch` exit=0；`git push` 成功 `c871662..8b381f7` |
| 数据完整性 | 源码与照片库完整；仅 `photos/未标题-2.png` 缺失（此前"移除示例照片"提交所致）；48 个 `.git` 游离对象丢失但**不被任何引用**，无影响 |

## 三、⚠️ 已知风险（待用户决策）

1. **网盘同步会再次破坏 `.git`**：建议在百度网盘客户端将 `.git` 加入同步排除，或把仓库移出 `同步` 目录——否则本故障会复发。
2. **隐私数据已被 git 跟踪**（`.gitignore` 规则对已跟踪文件无效）：
   - `photos/` 190 个文件（私人照片库）
   - `identity_db.sqlite`（身份数据库）
   - 处置选项：① `git rm --cached` 停止后续跟踪（历史仍含旧数据）；② 重写历史彻底清除（风险高，需备份）；③ 维持现状。

## 四、故意未提交的产物

- 根目录 `final_extra_tests.xml`、`final_keyboard_retest.xml`、`final_nonvisual_tests.xml`、`final_ui_retest.xml`、`final_visual_tests.xml`：pytest 报告，**故意不入库**（如需归档再单独提交）。

## 五、2026-10-07 Windows 发布打包

| 文件 | 说明 |
|---|---|
| `packaging/AIPhotoManager.spec` | PyInstaller onedir 配置；携带 OpenCLIP、InsightFace、YOLO、超分模型，不携带用户数据 |
| `packaging/build_windows.ps1` | 一键生成 `release/windows/AIPhotoManager/` 和发布 ZIP |
| `packaging/RELEASE_README.txt` | 随包使用说明与 Fursee 外部环境要求 |

- `main.py`：冻结版优先使用包内 Hugging Face 模型缓存。
- `main.py`：GUI 导入位于受保护的 `main()` 内；冻结版顶层导入或启动异常写入程序目录 `startup_error.log`，便于无控制台诊断。
- `core/model_hub.py`：冻结版 InsightFace 优先使用包内模型目录。
- Fursee 仍使用独立 `fursee_test` Conda 环境和外部 Fursee 目录，未改动核心链路。
- PyInstaller 6 的 `SPECPATH` 为 spec 所在目录；发布配置已按该语义解析项目根目录。
- `packaging/build_windows.ps1 -SkipArchive` 可用于构建后先做启动验收，再生成正式 ZIP。
- spec 排除 PATH 污染带入的 Poppler ICU 78；Qt 6.11 使用 Windows 系统 ICU，避免 `QtWidgets` 启动时 WinError 127。
- `release/AIPhotoManager-Final-Stable-Windows-x64.7z.001`～`.003` 是 1,900 MiB 分卷，7-Zip 完整性测试通过；`release/SHA256SUMS.txt` 记录分卷和原 ZIP 的 SHA-256，供 Release 附件校验。原 ZIP 不应作为单个 GitHub Release 附件上传。

## 六、2026-10-14 时刻 / 回忆功能开发

- 新增 `core/moments.py`：使用独立 `moments.sqlite` 保存时刻、心情、文字、地点、氛围及照片关联；所有操作不修改原始照片，也不改动身份数据库。
- 自动建议按 EXIF/文件名/文件时间分组，并排除已经归入时刻的照片。
- 新增 `ui/moments_page.py`：独立的时间线与详情页，支持新建/编辑/删除记录、心情强度、地点、氛围、正文、多照片关联，以及可取消的后台自动整理。
- `ui/components/icons.py` 新增回忆册线性图标。
- `ui/bottom_nav.py` 在末尾新增“回忆”入口，既有 0～9 页面索引保持不变。
- `ui/main_window_v3.py` 已挂载“时刻与回忆”页面，并复用现有照片预览入口。
- 全局搜索新增“时刻与回忆”分区，可按标题、心情、地点、正文及照片名查找并跳转。
- 主窗口关闭流程会请求取消并等待“自动整理”线程结束，不会提前销毁仍运行的 `QThread`。
- `ui/overview_mixin.py` 在进入回忆页时刷新时间线。
- 自动整理在逐张读取拍摄时间时检查取消请求；手动保存仅写路径关联，不在 UI 线程重复解码原图。
- 回忆数据库采用懒加载，主窗口首帧和不访问回忆功能的测试不会创建或打开 `moments.sqlite`。
- 新增 `tests/test_moments.py`：临时库覆盖 CRUD、持久化、搜索、原图保护、时间分组、排除、取消与离屏 UI，不访问生产照片库。
- `tests/test_bottom_nav.py` 更新为 11 个导航项；`.gitignore` 排除本地 `moments.sqlite*` 用户数据。
- `tests/test_duplicates.py`、`tests/test_search_dock.py`、`tests/test_phase3_ui.py` 的导航契约同步为 11 页，并验证回忆页追加在索引 10。
- `README.md` 已补充时刻/心情记录、独立数据库、自动建议与搜索说明；缩略图迟到回调在页面销毁后会安全丢弃。
- `core/moments.py` 可只读汇总回忆照片已有的角色和 AI 分类信息；使用 SQLite 只读连接，不加载模型、不写身份库。
- 回忆详情后台汇总参与角色和已有 AI 分类，切换记录会取消旧读取；读取失败显示可恢复状态，关闭时与自动整理线程一起安全回收。
- `tests/test_moments.py` 新增只读角色/分类复用、损坏数据库可见错误和关闭状态复位覆盖。
- `tests/test_global_search.py` 覆盖回忆结果渲染与跳转；README 标明详情只读复用角色和 AI 分类、不重新推理。
- 2026-10-14 最终验收：回忆功能、全局搜索、底部导航、关闭流程聚焦回归 52 项全部通过；搜索面板、Phase 3 UI 与组件兼容回归 41 项全部通过。
- 重复照片模块 16 项单独回归全部通过；一次快速运行在打印 12 个通过标记后出现 Windows 原生退出码 `0xC0000409`，随后详细模式与最终串行回归均为 16/16、exit=0。该现象未能稳定复现、根因尚未确认；没有证据表明它由回忆功能或断言失败触发。
- `core/moments.py`、`ui/moments_page.py` 及集成文件通过 `py_compile`；生产 `MainWindow` 离屏启动、显示、关闭及缩略图线程回收冒烟测试 exit=0。
- 真实界面检查已确认“回忆”空状态、时间线布局和新建记录表单显示完整；未写入生产回忆记录。
- 自动整理的目录遍历改为可中断的 `os.walk`，取消请求可在发现文件阶段立即生效，不必等待全目录扫描完成。
- `tests/test_moments.py` 新增生产版 `_SuggestionWorker` 完成信号、目录扫描取消、关闭超时保留运行中线程引用等生命周期覆盖。
- 本轮共执行 109 项互不重复的聚焦/兼容测试，全部通过；仅保留一项现有 `QMouseEvent.pos()` 弃用警告。

## 七、2026-11-28 智能相似照片与连拍审阅

- 已核对现有 `core/visual_search/`、重复照片页和回忆入口，复用 OpenCLIP、FAISS、MD5 和后台任务方式。
- `core/visual_search/index.py` 增加索引与元数据一致性检查、MD5 副本记录、失效向量增量清理及向量归一化校验。所有修改仅涉及视觉索引缓存。
- `index.py`、`embedding.py`、`search.py` 复用持久化参考向量，缓存外部参考图编码，串行化 OpenCLIP 推理，提供可取消的库枚举及 GPU 初始化失败后的 CPU 回退。
- `core/moments.py` 暴露可关闭修改时间回退的拍摄时间读取，`core/visual_duplicates.py` 暴露轻量照片 dHash，供连拍审阅共用。
- 新增 `core/visual_search/similarity_groups.py`，提供多种相似组、拍摄时间和 dHash 缓存，以及独立 SQLite 审阅记录。
- 新增 `core/visual_search/similarity_service.py`，按照片路径执行过滤，角色与收藏通过 SQLite 只读连接读取，增量更新与分组不接触生产身份数据。
- 新增 `ui/smart_search_page.py`，以图找图、相似度和角色/收藏/日期筛选、分组浏览/勾选审阅均使用可取消后台任务，复用现有缩略图。
- `ui/main_window_v3.py`、`ui/bottom_nav.py` 接入第 12 个导航入口与线程回收；旧页面索引保持不变。`tests/test_bottom_nav.py`、`test_duplicates.py`、`test_phase3_ui.py`、`test_search_dock.py` 同步导航契约，`README.md` 添加操作说明。
- 连拍优先在拍摄时间窗内检测，已审阅分组保留内容签名和原组记录，阈值变化后仍可浏览有效成员。
- `tests/test_smart_search.py` 使用临时照片、SQLite、真实 FAISS 和替代编码器覆盖筛选、多检测、增量更新、恢复、人工审阅、CPU 回退和 UI 线程。
- `ui/settings_center.py` 和主窗口在智能搜索使用共享索引期间推迟清除缓存；底部导航在窄窗口内缩小槽位。离屏测试等待任务时让出 Python 执行权。
- 外部参考图缓存键包含模型版本；损坏或解码尺寸异常的指纹不会阻断整批。测试增加三成员组调整和共享索引重建保护。
- 验证记录：核心/真实 CPU OpenCLIP/FAISS/连拍/回忆/聚类回归 73 项通过，导航/设置/关闭/搜索回归 70 项通过；末轮 47 项聚焦复测通过，含新增重建互斥验证。主窗口回归前后生产身份库和设置文件 SHA-256 一致；CUDA 回退用模拟测试覆盖，当前 PyTorch 为 CPU 构建。

## 八、连拍组内选片

- 新增 `core/photo_quality/burst_review.py`，复用清晰度和曝光指标，结合高光溢出与图像尺寸做组内推荐。评估照片签名，在文件变化或解码失败时提示。
- `core/visual_search/similarity_service.py`、`ui/smart_search_page.py` 将推荐接入可取消后台任务。推荐显示原因并保留手动勾选状态。相同文件等价，分数接近时交给用户选择。
- `tests/test_smart_search.py` 补充实际图像评分、文件变更跳过和勾选状态验证，`README.md` 增加使用说明。
- 核心、页面和既有照片质量回归通过 19 项。

## 九、视频内容搜索

- `core/video_frames.py` 提供可搜索帧枚举，按源文件版本、照片目录和已写出的帧验证抽帧记录。
- 新增 `core/visual_search/video_search.py` 复用 OpenCLIP/FAISS，按抽帧记录定位原视频与时间点，并合并同一视频相邻命中。
- 新增 `ui/video_search_tab.py` 提供结果列表、抽帧预览和 Qt 本地视频播放。
- `ui/smart_search_page.py` 接入视频搜索标签页并共用任务进度、取消和关闭回收。README 补充入口与采样限制。
- 新增 `tests/test_video_search.py`，验证真实视频抽帧、FAISS 查询与重启复用、原视频保护、变更过滤、取消和播放器跳转。
- 视频、选片、抽帧、后台任务与关闭测试共 41 项通过，含本地播放器真实跳转。
- `core/video_frames.py`、`ui/media_tasks.py` 添加可选场景变化取帧和独立任务签名。既有定时模式和抽帧记录可继续使用。
- `tests/test_video_search.py` 增加短镜头场景采样、固定间隔保留和再次运行复用验证。
- 使用公开样图合成 3 秒视频，真实 CPU OpenCLIP 和 FAISS 命中「猫」所在的 1.000 秒，重建进程内索引对象后结果一致，原视频 SHA-256 一致。
- `core/visual_search/index.py`、`video_search.py` 仅取有视频来源的向量做文本相似度排序，避免查询视频时对普通照片做全库排序。
- 智能搜索中的「选择视频抽帧」按钮直接打开原有抽帧对话框，页面测试覆盖该入口。

## 十、中文检索评测

- 新增 `tools/evaluate_visual_search.py`，在本地标注图库上比较原句和关键词扩展，输出 Recall@K、nDCG@K 和耗时。脚本使用现有模型缓存，生产搜索及索引不受影响。
- `core/visual_search/query.py` 修正文档关于排名的表述，README 记录评测入口。
- 缓存的原有 OpenCLIP ViT-L-14/DataComp 在 12 张公开样图、6 条中文查询的 CPU 冒烟中，前三名召回由 3/6 提升到 5/6。此小样本仅验证评测流程，无法代表兽展图库。
- 新增 `tests/test_visual_search_evaluation.py` 验证原句与扩展的独立指标和无效标注；评测 CLI 把模型日志发到标准错误，保留标准输出为 JSON。
- 最终相关测试 75 项通过，含真实 CPU 模型、视频播放、FAISS 兼容性和任务关闭。界面回归初跑 64 项断言通过后遇 Windows 原生退出异常，按实际应用流程回收缩略图线程后复跑 64 项通过且正常退出，生产身份库和设置 SHA-256 一致。
- RTX 5060 Laptop GPU 实机验证：使用现有独立 CUDA 12.8 / PyTorch 2.8 运行环境，读取原有 OpenCLIP 代码及缓存，图像与文本均生成 768 维归一化向量，PyTorch 峰值分配 1657 MiB。主程序使用的 Python 3.10 仍装 CPU 版 PyTorch，尚未验证其 CUDA 发布组合；未安装候选模型或改动任何环境。
- 评测 CLI 单独用实际缓存权重运行通过，标准输出可解析为 JSON。首次把 CLI 子进程接在已加载模型的视频冒烟后执行时，子进程返回 1 且未捕获详细原因；视频断言已先通过，独立 CLI 以 0 退出。
- 同一批 12 张图、6 条查询的 ViT-B-32/LAION 对照中，关键词扩展后 Recall@3 为 5/6，nDCG@3 为 0.6885，低于 ViT-L-14 的 0.8333。合成向量纯分组跑通 5,000 和 15,000 张规模，约 1 秒、13 秒，未包含实际读取、解码和向量生成。

## 十一、视频时间点校准

- 新入口接入后，最后一批 60 项测试通过并正常退出，身份库和设置文件校验一致。
- `core/video_frames.py` 新任务优先记录解码器时间戳，缺失时按帧率推算。旧抽帧任务沿用原有帧命名和续跑方式。新任务按输出目录分别记录。
- `tests/test_video_frames.py` 覆盖不均匀解码时间戳、缺失时间戳回退、旧任务续跑与多个输出目录。
- `ui/video_search_tab.py` 显示亚秒命中时间，`tests/test_video_search.py` 验证毫秒值传给播放器，README 记录旧任务兼容性。实际合成 VFR MP4 的第 10 帧解码时间为 500 ms，抽帧记录为 0 / 500 ms，源文件校验一致。
- 视频检索合并同一视频内时间接近且视觉相似的画面，保留相邻但内容不同的镜头。测试覆盖红蓝场景在四秒窗口内同时命中。
- 时间点和去重调整后的最后一轮回归 46 项通过。针对视频、关闭、写入失败恢复的另一轮验收 26 项通过。

## 十二、兽展图库中文搜图对照

- `tools/evaluate_visual_search.py` 支持仅从本地目录加载 EmbeddingGemma 2 的文本和视觉编码器，记录模型加载时间、查询中位耗时及 CUDA 峰值分配。
- 从本地图库按是否有身份记录分层抽取 80 张、用内容哈希去重，手工按可见画面标注 16 个中文查询。样本映射、联系表、标注及评测用模型和 Python 依赖存放在 AppData 的独立评测目录。此轮只在评测解释器内使用依赖。
- `core/visual_search/embedding.py` 对缺少 `visual.output_dim` 的 OpenCLIP 视觉编码器从模型配置读取 `embed_dim`，模型完成初始化后才标记为已加载。
- `tests/test_smart_search.py` 覆盖 OpenCLIP 视觉塔通过配置读取维度的分支。
- `README.md` 记录评测 CLI 的本地 Gemma 参数及独立评测依赖。
- RTX 5060 上 80 张图、16 条人工标注查询的指标为 Recall@5 / nDCG@5。OpenCLIP 原句 0.1064 / 0.0580，扩展 0.2547 / 0.2395。SigLIP 2 Base 原句 0.5728 / 0.5352，扩展 0.2707 / 0.2954。EmbeddingGemma 2 原句 0.6936 / 0.7634，扩展 0.5689 / 0.4583。PyTorch 峰值显存分别约 1657、1449、1156 MiB。GPU 对照使用独立 Python 3.12 环境，EmbeddingGemma 2 使用 BF16。生产默认模型沿用 OpenCLIP。
- 最后一轮在主程序 Python 3.10 环境运行视觉搜索、评测 CLI、智能搜索、索引 UI 及全局搜索回归，76 项通过，包含真实 OpenCLIP CPU 推理。
- 追加导航、主窗口与视频内容回归 30 项通过，两批共 106 项。追加测试前后生产身份库 SHA-256 一致。底部导航仍有现存的 `QMouseEvent.pos()` 弃用警告。

## 十三、2026-12-03 推送失败抢修（GitHub 100MB 限制 + 网盘二次损坏）

**现象**：Codex 点「Push changes」报 `Failed to push changes`（命令 `git -c safe.bareRepository=explicit -c core.hooksPath=NUL -c core.fsmonitor= push --porcelain origin`）。

**两个真实原因（实测）**

| # | 原因 | 证据 |
|---|---|---|
| 1 | 最新提交 `30bfd45` 把 **7.8 GB 构建产物**提交进去：`release/` 下 `.7z.001/.002`（各 1.99 GB）、`.7z.003`（1.49 GB）、`.zip`（1.18 GB）、`initial-build-unverified.zip`（1.19 GB），外加整个 PySide6 运行时 DLL 目录。GitHub **单文件 100 MB** 上限 → 服务端必然拒绝 | `git ls-tree -r -l HEAD` 显示 1,992,294,400 字节的 blob |
| 2 | 网盘再次破坏 `.git`：91 个 `*.baiduyun.uploading.cfg`、坏 ref `refs/heads/main.baiduyun.uploading.cfg`（435 B 二进制，`git fsck` 直接 `fatal: bad object`）、一个只剩 `.idx` 缺 `.pack` 的孤立包 | 2026-10-07 已发生过 578 个同类文件，这是复发 |

**处置（已执行）**

1. 删除坏 ref + `FETCH_HEAD.baiduyun.uploading.cfg` + 91 个对象垃圾（`*.baiduyun.uploading.cfg`），`git fsck` 恢复 exit=0。
2. `git reset --soft c8f56ce` 保留工作区，`.gitignore` 追加 `release/`、`*.7z`、`*.7z.*`，`git rm -r --cached release` 后重新提交：**48 文件 / 4,328 增 / 152 删**，最大文件 `identity_db.sqlite` 5.41 MB。
3. push 成功：`c8f56ce..9fa3664`（新 HEAD = `9fa3664 Add memories, smart photo and video search, and offline evaluation`）。
4. 本地清理：`git reflog expire --expire=now --all` + `git prune --expire=now`，`.git` **10.8 GB → 0.571 GB**，C 盘释放约 10.6 GB。

**现状**

- 远端 `main` = `9fa3664`，与本地一致；`git fsck` exit=0；跟踪文件 353 个。
- `release/` 的 **22.6 GB** 构建产物仍完整保留在本地工作区，只是不再被 Git 跟踪。

**教训（下次别再踩）**

1. `release/`、`dist/`、`build/` 一律不进库；要发版走 **GitHub Releases**（单文件上限 2 GB，1.99 GB 分卷刚好合规），不要塞进提交。
2. **仓库必须移出百度网盘同步目录**（`Desktop\同步\`）。这是同一故障第二次发生；要么移动仓库到非同步盘（如 `C:\Users\33466\Projects\AIPhotoManager`），要么在网盘客户端把 `.git` 加入排除。
3. 网络不是这次的原因：**HTTPS 到 github.com 会 20 秒超时**（本机限制），但 **SSH 走 `ssh.github.com:443` 是通的**，remote 保持 `git@github.com:...` 即可。
4. 隐私项仍未处理（见第三节）：`photos/`（190 张私人照片）与 `identity_db.sqlite` 仍在历史中，仓库若为公开状态需另行评估。
