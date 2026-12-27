# 开发与发布

[返回项目首页](../README.md) · [安装与配置](usage.md)

## 生成 Windows CPU 发行包（维护者）

**发布的是整个文件夹的 ZIP，不是单独的 exe。** 包内有 `SPFinder/SPFinder.exe`、`_internal/`（Python、前端、推理运行库等）和 `README-Windows.txt`。无需另加 .bat 或 .cmd。源码版保留 `start.cmd`、`setup.cmd`、`build.cmd`；视觉模型由用户主动下载。

1. 本项目采用 MIT 许可证。发布前请核对所打包依赖的再分发要求，备齐第三方许可与声明。构建会复制根目录的 `LICENSE`，并从 Python 和独立构建环境中的软件包收集许可文本，生成 `THIRD_PARTY_NOTICES.txt`。两份文件都在 `_internal/` 下。打包只收集 CPU 推理所需的 ONNX Runtime 组件，不分发转换工具、测试或示例模型。升级依赖后请复核许可并实测推理。请勿在 web 目录放私人文件。
2. **使用 GitHub Actions**：推送和拉取请求会在 Linux、Windows 跑单元测试和启动检查。到 Actions → Test and build SPFinder → Run workflow 选择待发布的代码运行。Windows 构建会解压 ZIP 并再次验证启动。发布前勾选 `test_model`，让临时运行器用解压后的 EXE 下载并校验模型，离线处理合成图片、生成推荐并测试导出；模型和测试数据不会写入 ZIP。全绿后从 Artifacts 下载 `SPFinder-Windows-x64-CPU.zip`，工作流摘要显示 SHA-256。此流程不自动发布 Release。
3. **或在 Windows 本机构建**：使用干净的 x64 源码目录和 64 位 Python 3.12，运行 `build.cmd`。脚本创建独立的 `.build-venv`，用 PyInstaller 生成目录式 CPU 版，校验启动和网页资源后生成 `dist\SPFinder-Windows-x64-CPU.zip`。再次构建前先移走旧输出目录与同名 ZIP。可用 PowerShell 的 `Get-FileHash .\dist\SPFinder-Windows-x64-CPU.zip` 计算 SHA-256。
4. 在未装 Python 的干净 Windows 上解压成品，验证启动、设置、模型下载、筛选、导出、撤销和教程配图。检查没有个人数据或授权文件。确认无误后从同一提交创建版本标签，手动把 ZIP 附加到 Release，例如改名为 `SPFinder-v0.1.0-Windows-x64-CPU.zip`，在说明中给出校验值与首次使用步骤。不要重复压缩，也不要上传整个 dist。

## 测试

个人版与基础版共用单元测试和启动测试。安装 Playwright 和 Chromium 后可运行 `.venv/bin/python tests/personal_browser.py`。脚本在隔离库中生成测试图，使用模拟的 PixAI、下载源和图文推理，覆盖默认不分析、按需下载、保存启用、积压备注、预览草稿、提交、纠错、批量评分、编辑与移除。模型生命周期测试使用可控计时器，不需要显卡或千问服务。个人版运行环境和模型另见[安装说明](personal.md)。

在仓库根目录安装依赖后运行：

```bash
.venv/bin/python tests/run.py
.venv/bin/python tests/smoke.py
```

Windows 上使用 `.venv\Scripts\python.exe` 替换上述解释器。测试运行器会在导入应用前设置独立的空数据目录。

浏览器测试需要 Playwright、Chromium 和已经校验的本地模型。`SPF_DATA` 仅用于隔离测试，必须指向项目内的独立子目录，优先级高于便携模式。先在一个终端启动全新的测试实例：

```bash
mkdir -p .tmp && data="$(mktemp -d .tmp/browser-XXXXXXXX)" && \
  SPF_DATA="$data" SPF_PORT=8766 ./start.sh
```

再在另一个终端中将 `SPF_TEST_MODEL` 设为本地 `vision.onnx` 的绝对路径并运行：

```bash
.venv/bin/python tests/browser.py
```

测试使用合成图片，不依赖个人图库。若修改测试端口，请在两个终端中指定相同的 `SPF_PORT`。
