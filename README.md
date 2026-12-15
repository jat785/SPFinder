# SPFinder

[![CI](https://github.com/jat785/SPFinder/actions/workflows/check.yml/badge.svg)](https://github.com/jat785/SPFinder/actions/workflows/check.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab)

SPFinder 是一个在本机运行的图片推荐与筛选工具。给它一个收藏夹，它会从候选图片中找出你可能喜欢的作品。完成筛选后，它会根据你的决定和星级调整下一批推荐。

[快速开始](#快速开始) · [使用指南](docs/usage.md) · [开发与发布](docs/development.md) · [反馈问题](https://github.com/jat785/SPFinder/issues)

![SPFinder 每日发现：使用合成风景图演示本地推荐、星级评分与筛选](docs/preview.png)

## 可以做什么

- **整理本地图库**：用已有收藏作为起点，按内容去重，从候选目录中挑图。没有收藏也能从随机探索开始。
- **每天发现新作品**：默认每天推荐 50 张，兼顾相似作品和新风格。可选接入 Danbooru、Yande.re、Konachan 和 Pixiv。
- **快速筛选**：支持大图预览、快捷键、批量操作、撤销和重新打分。保留会导出原图；只想提供评分而不保存原图时，选择「纯养料」。
- **查看偏好变化**：按来源查看保留率，了解哪些标签更常出现在自己的收藏里。

图片特征提取和排序在本机完成，默认使用 CPU，也支持 NVIDIA CUDA。准备好模型后，取消勾选所有图站即可离线使用。[联网与隐私说明](docs/usage.md#联网与隐私)

## 快速开始

### Windows x64

- **[下载 Windows 免安装版](https://github.com/jat785/SPFinder/releases/latest)**：选择文件名以 `Windows-x64-CPU.zip` 结尾的压缩包，全部解压后双击 `SPFinder.exe`。保留旁边的 `_internal` 文件夹，无须另装 Python。
- **源码运行**：安装 64 位 Python 3.12 或更高版本，下载并解压源码，双击 `start.cmd`。首次启动会安装依赖。

### Linux

准备 Python 3.12 或更高版本、venv 和 pip。以下命令安装 CPU 版：

```bash
git clone https://github.com/jat785/SPFinder.git
cd SPFinder
SPF_RUNTIME=cpu ./setup.sh
./start.sh
```

### 生成第一批推荐

1. 打开 [本地界面](http://127.0.0.1:8765/)，点「设置模型与存储」，选择联网方式，点「保存并下载模型」。首次需要下载约 355 MiB 的 SigLIP 2 视觉模型。
2. 想先用自己的图片试试？取消勾选所有图站，填写本地候选目录和独立的导出目录。收藏目录可选，原文件不会被移动。
3. 保存设置，点「生成推荐」。打开大图后，用方向键切换，按 `1`–`5` 打分，`K` 保留，`D` 不喜欢，`S` 只记录评分。

使用时请保持后台窗口运行。服务只供本机访问，不要将端口暴露到公网。提交问题时请隐去个人路径、授权码和令牌。

## 更多说明

- [推荐规则与定时任务](docs/usage.md#视觉计算与定时任务) · [数据备份与便携模式](docs/usage.md#数据目录) · [Pixiv 授权](web/pixiv.md)
- [运行测试](docs/development.md#测试) · [构建 Windows 发行包](docs/development.md#生成-windows-cpu-发行包维护者)

## 许可证

SPFinder 源码采用 [MIT 许可证](LICENSE)。第三方依赖、模型及图片的权利归各自权利人所有。使用在线来源时，请遵守相应平台的规则和作品授权。
