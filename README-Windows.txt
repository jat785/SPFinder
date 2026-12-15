SPFinder ｜ Windows x64 CPU 免安装版

1. 右键 ZIP → 全部解压。保留 _internal 文件夹，双击 SPFinder.exe，不需要安装 Python。
2. 保持后台窗口打开。浏览器未自动打开时，访问 http://127.0.0.1:8765/ 。
3. 在「设置模型与存储」选择目录和联网方式，点「保存并下载模型」（约 355 MiB）。
   已有匹配的 vision.onnx 时，选择它所在的目录，点「保存」即可。
4. 可先取消勾选所有图站，填写本地候选和独立的导出目录，保存后点「生成推荐」。
5. 退出时在后台窗口按 Ctrl+C。升级时先退出，将新版本解压到另一个文件夹。

默认数据位置：%LOCALAPPDATA%\SPFinder 。不要分享其中的设置、数据库或授权文件。
若已启用便携模式，请备份并迁移 portable.flag 和 userdata 文件夹。

项目许可和第三方声明见 _internal 下的 LICENSE 与 THIRD_PARTY_NOTICES.txt。
