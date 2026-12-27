# SPFinder · 二次元美图个性化推荐与筛选

[![CI](https://github.com/jat785/SPFinder/actions/workflows/check.yml/badge.svg)](https://github.com/jat785/SPFinder/actions/workflows/check.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab)

**SPFinder 根据你的喜好，从本地图库和插画网站中推荐二次元美图。** 从你平时收藏的插画开始，它就会优先推荐画风、配色或构图相近的作品。

同一个角色，你更喜欢清透的水彩风，还是细腻的厚涂？筛选时，保留喜欢的图，对不合口味的作品点「不喜欢」，也可以打 1–5 星。SPFinder 会在本机根据这些反馈调整下一批推荐，同时留出一些位置，让你发现收藏夹里还没有的新风格。

[快速开始](#快速开始) · [个人版与预览备注](docs/personal.md) · [使用指南](docs/usage.md) · [开发与发布](docs/development.md) · [反馈问题](https://github.com/jat785/SPFinder/issues)

![SPFinder 每日发现：使用合成风景图演示本地推荐、星级评分与筛选](docs/preview.png)

## 可以做什么

- **从零开始也能推荐**：没有现成的收藏夹？先随机探索，筛选几张喜欢和不喜欢的作品，下一批就会参考你的选择。
- **每天发现新作品**：默认每天最多推荐 50 张，按图片内容去重。可以只筛选本地图片，也可以接入 Pixiv、Danbooru、Yande.re 和 Konachan。
- **快速筛选**：支持大图预览、快捷键、批量操作、撤销和重新打分。保留会导出原图；只想提供评分而不保存原图时，选择「纯养料」。
- **查看偏好变化**：按来源查看保留率，了解哪些标签更常出现在自己的收藏里。

图片特征提取和排序在本机完成，默认使用 CPU，也支持 NVIDIA CUDA。准备好模型后，取消勾选所有图站即可离线使用。[联网与隐私说明](docs/usage.md#联网与隐私)

## 个人版 · Linux 源码

在大图预览中直接写下喜欢和反感的细节。也可以从「训练集」批量添加图片，逐张评分和写备注。PixAI 提取视觉特征，个人模型根据反馈在本机更新。**无需安装千问四。** 默认用图片和评分训练，备注仅保存在本机。想让 AI 理解文字细节并复核候选图，可在「设置 → 偏好备注分析」按需下载一款 Qwen3-VL-2B 模型，或选择已有的千问四服务。

安装个人版请在仓库根目录执行 `./setup-personal.sh`。已有筛选记录的用户请在首次启动前查看[迁移、模型选择和使用说明](docs/personal.md)。下方快速开始介绍 SigLIP 2 基础版。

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
2. 在「已有收藏」中填入你收藏插画的文件夹路径，让第一批推荐就能参考你的喜好。没有收藏可以留空。只想在本地挑图时，取消勾选所有图站，再填写单独的本地候选目录和导出目录。原文件不会被移动。
3. 保存设置，点「生成推荐」。打开大图后，用方向键切换，按 `1`–`5` 打分，`K` 保留，`D` 不喜欢，`S` 只记录评分。

使用时请保持后台窗口运行。服务只供本机访问，不要将端口暴露到公网。提交问题时请隐去个人路径、授权码和令牌。

## 更多说明

- [推荐规则与定时任务](docs/usage.md#视觉计算与定时任务) · [数据备份与便携模式](docs/usage.md#数据目录) · [Pixiv 授权](web/pixiv.md)
- [运行测试](docs/development.md#测试) · [构建 Windows 发行包](docs/development.md#生成-windows-cpu-发行包维护者)

## 许可证

SPFinder 源码采用 [MIT 许可证](LICENSE)。第三方依赖、模型及图片的权利归各自权利人所有。使用在线来源时，请遵守相应平台的规则和作品授权。
