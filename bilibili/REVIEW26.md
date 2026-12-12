# 视频下载器 2.6 使用指南

Windows 2.6.0 对应 Android 1.1.0（1100）。从 [GitHub 正式发布页](https://github.com/WKing-1217/video-downloader/releases/tag/v2.6.0) 下载安装包，已有用户可在应用内检查更新。

## 第一次体验

1. Windows 双击 `VideoDownloader-Windows-Setup.exe` 安装或升级。源码开发者若要隔离试用，可运行 `preview-2.6.bat`。它优先启动本地打包程序，在 `build/v26/preview-profile` 下保存独立配置、作品库和默认下载文件。预览默认关闭自动更新和自动读取浏览器登录状态。正式版原有媒体不会自动导入这里。
2. 直接粘贴一条作品按回车可按默认格式下载。输入框内的调节图标可打开下载选项。多条链接会先显示选择列表。Windows 按 Ctrl+J 打开全部任务，或从设置进入。暂未下载的链接可调整顺序，意外退出或重新打开时需点继续。
3. Android 在手机上打开 `VideoDownloader-Android.apk` 覆盖升级。请保留旧版应用，卸载可能清除应用私有记录。作品页的“更多”可打开分类、标签和可用的媒体工具。

## 任务与下载

- Windows 可以选择 1 到 4 项并发，默认 1 项，最多 200 个待处理任务。Android 串行处理，最多等待 64 项。暂停会停止任务，恢复时尽量复用缓存，能否精确从中断位置续传取决于来源。安卓本地文件导入与编辑不进入持久队列。
- 任务按作品标识和导出选项去重。分享凭据不会保存在待处理网址中，个别平台恢复时可能需要重新粘贴有效分享链接。Windows 有网络、写入权限、登录、不可见和解析异常等分类提示，可在任务列表复制脱敏诊断。
- 可以设置画质上限、优先高帧率、仅封面、原始图片、音轨格式和平台字幕。所选参数受平台提供的媒体、访问权限和原始清晰度限制。FLAC 不会修复有损音源。链接提取支持原始音轨、MP3、AAC、FLAC，Windows 本地视频的快捷提取默认使用 MP3。
- 抖音图文先预览再选图，也可以只保存实况片段或配乐。完整作品需要所选素材全部通过校验。重试可以复用重新校验通过的素材。实况要求源站提供真实动态视频。下载后在作品库打开图文可分别查看。
- B 站普通视频可以在预览里勾选分 P。YouTube 请粘贴明确的公开播放列表网址并预览，最多从前 100 项中选取可用作品。带视频 ID 的 watch 链接只处理该视频。Instagram 支持单视频或纯图片帖子，暂不支持混合轮播。小红书、微博、TikTok、西瓜视频和 Pinterest 已接入部分单作品链接，未逐站完成在线验收。快手与 B 站整季未接入。

## 整理和导出

Windows 在作品库中打开“筛选”“管理”或作品右键菜单。支持收藏、置顶、分组、标签、按来源筛选、批量移动、查重和回收站。查重范围是可读取的单文件，图文文件夹不参与。批量移动逐项执行，途中停止时请检查目标和原目录。删除整部作品可选移到回收站。图文内单张图片删除和清空回收站需要确认，执行后不能从回收站恢复。安卓回收站隐藏作品记录，文件仍保留在保存位置。

媒体工具按选中的素材类型显示，包括裁剪、压缩、格式转换、静音、视频合并、截图、GIF、图文配乐转 MP4、提取文字字幕和合入 MKV 软字幕。处理结果另存，预留足够临时空间。GIF 最长 60 秒。平台字幕可选 SRT、VTT 或 TXT，实际可用语种取决于来源。外挂字幕是独立文件，移动或回收视频时字幕会留在原位置。

Windows 另有本地语音识别。第一次使用需要确认下载约 78 MB 的 [Whisper Tiny 模型](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-tiny.bin)，下载过慢时尝试 HF Mirror。文件校验通过后可离线识别，生成原文、英文翻译或原文与英文对照。自动转写和时间对齐可能有误，重要内容请校对。Android 本版支持平台字幕和已有字幕处理，未内置语音识别。

## 更新和复测

Windows 设置中的“解析内核”支持检查、导入和回退。仅接受与应用版本及接口匹配、由预置 Ed25519 公钥验签通过的内核包。安装前使用独立进程探测，后续任务加载生效。应用本体、底层依赖和 Android 仍随完整版本更新。本次完整安装包已内置最新解析模块，无需单独安装内核。

从项目根目录运行以下 PowerShell 命令。在执行最后两项联网检查前，请先将 $postUrl 设为自己有权下载的公开图文链接。站点检查由开发者按需运行，输出仅有站点、状态与数量，不在后台定时访问。

```powershell
& .\bilibili\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s bilibili -p "test*.py"
& .\bilibili\.venv\Scripts\python.exe -B -X utf8 bilibili/qa/export_packaged_probe.py --binary bilibili/dist/v26/VideoDownloader/VideoDownloader.exe
& .\bilibili\.venv\Scripts\python.exe -B -X utf8 bilibili/qa/acceptance26.py --worker bilibili/dist/v26/VideoDownloader/download-worker.exe --bundle bilibili/build/v26/engine.vde
& .\bilibili\.venv\Scripts\python.exe -B -X utf8 bilibili/qa/preview_v26.py bilibili/build/v26 --url $postUrl
& .\bilibili\.venv\Scripts\python.exe -B -X utf8 bilibili/qa/platform_check.py $postUrl
```

开发签名私钥经当前 Windows 用户的 DPAPI 保护，位于 `%LOCALAPPDATA%\LocalVideoDownloaderDeveloper\engine-key.dat`。请随开发者 Windows 账户资料妥善备份。不要将私钥放入源码、安装包或公共发布目录。本次发布不附带开发测试用的内核包。
