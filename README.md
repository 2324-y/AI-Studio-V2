<a name="studio-top"></a>
<h1 align="center"><img width="42" align="absmiddle" alt="" src="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/studio.png"> AI Studio</h1>

<p align="center"><strong>一条旁白，多种剪法。</strong><br>面向短视频团队的自动剪辑工作台</p>

<p align="center"><img width="419" alt="Python 3.12 · PostgreSQL 16 · ASR faster-whisper · Video FFmpeg" src="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/badges.png"></p>
<p align="center"><a href="#demo">剪辑示例</a> · <a href="#核心功能">核心功能</a> · <a href="#系统架构">系统架构</a> · <a href="#技术栈">技术栈</a> · <a href="#开发指南">开发指南</a></p>

<a name="demo"></a>
<p align="center"><img width="100%" alt="晨间咖啡店 · 跟着店主、靠近咖啡、走过街角三组同步分镜" src="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/demo.gif"></p>

<details>
<summary><strong>有声演示 · 00:12</strong> · 钢琴与咖啡店环境声，旁白以字幕呈现</summary>

[下载有声演示（MP4 · 1.88 MB）](https://github.com/2324-y/AI-Studio-V2/raw/refs/heads/presentation/assets/coffee.mp4) · [查看视频文件](https://github.com/2324-y/AI-Studio-V2/blob/presentation/assets/coffee.mp4)

</details>

## 剪辑示例

同一句旁白，分别从店主、咖啡和路人的视角，讲述街角咖啡店的早晨。

> 天刚亮，街角就飘出了咖啡香。第一杯，留给早起的人。

| 版本 | 0–3 秒 · 天刚亮 | 3–8 秒 · 咖啡香 | 8–12 秒 · 早起的人 |
| --- | --- | --- | --- |
| **跟着店主** | 推开店门 | 称豆、压粉 | 递出第一杯 |
| **靠近咖啡** | 晨光落在咖啡豆上 | 浓缩液流下 | 杯中拉花 |
| **走过街角** | 街角亮起一盏灯 | 路人在橱窗前驻足 | 自行车上多了一杯咖啡 |

合成分镜采用相同切点，方便对照。实际剪辑时，各版本可根据镜头动作和旁白停顿分别选取切点。

## 核心功能

<picture>
  <source media="(max-width: 640px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/phone-dark.png">
  <source media="(max-width: 640px)" srcset="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/phone-light.png">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/wide-dark.png">
  <img width="100%" src="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/wide-light.png" alt="每批最多 100 条原片，可规划最多 20 条成片。自动编排、旁白驱动、音频混合、批量制作、画面去重、独立质检。">
</picture>

<details>
<summary><strong>素材分配与交付规则</strong></summary>

上传旁白和原片，选好要剪几条。AI Studio 根据旁白安排镜头、字幕和声音，检查同批作品有没有重复使用画面。通过质检后，你可以逐条预览和下载。

- **批量编排。** 每批最多容纳 100 条原片，可规划最多 20 条成片。一条旁白可以剪多个版本，多条旁白则逐条对应成片。
- **控制素材范围。** 每条旁白可以分别指定允许使用的素材，避免不同产品的画面混用。
- **同批画面去重。** 按原素材的帧区间分配镜头。同一条长素材可以分段使用。用过的原始帧即使经过裁剪、镜像或变速，也算已经用过。新批次可以重新选用。不同文件中的相似画面仍需另行判断。
- **旁白决定时长。** 系统按原声安排镜头、字幕、配乐和音效，保留旁白的自然语速与停顿。
- **逐条质检与交付。** 例如，计划剪 5 条，只有 3 条通过质检，就交付这 3 条并说明其余目标的处理结果。

</details>

## 系统架构

AI Studio 采用**模块化单体与独立执行进程**。单条剪辑与批量制作共用一套队列。Core 管理账号、素材归属和任务状态，四类执行进程按职责处理媒体和清理文件。

<p align="center"><img width="100%" alt="AI Studio 系统架构与媒体处理顺序" src="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/architecture.png"></p>

四类执行进程通过 Core 读写业务状态。每条成片依次经过素材分析、FineCut 编排、合成渲染和独立质检。清理按保留期限和文件占用情况单独执行。

<details>
<summary><strong>为什么把调度、渲染和清理分开？</strong></summary>

- **调度**按批次进入队列的顺序安排工作，通过执行租约区分当前任务和过期结果。
- **渲染**按剪辑计划合成画面和音轨。编码完成后还要核对时长、画面占用和音画同步。
- **清理**先确认文件已到期、没有活跃下载和其他引用，再按授权回收空间。

</details>

## 技术栈

| 模块 | 技术与组件 | 在项目中的作用 |
| --- | --- | --- |
| 浏览器工作台 | HTML5、CSS、JavaScript | 素材上传、队列进度、预览与下载 |
| 业务核心 | Python 3.12、WSGI、HTTPS | 账号、批次受理与内部接口 |
| 数据管理 | PostgreSQL 16、Psycopg 3 | 事务、批次归属与任务状态 |
| 任务调度 | FIFO 队列、执行租约、独立进程 | 按序派发、超时处理与重启恢复 |
| 语音识别 | faster-whisper、CTranslate2 | 本地 CPU 转写，提取旁白时间信息 |
| 语音活动检测 | Silero VAD、ONNX Runtime | 辅助识别人声片段与停顿 |
| 剪辑规划 | FineCut、源帧区间分配 | 选镜、切点与批内画面复用检查 |
| 媒体处理 | FFmpeg、FFprobe | 探测真实音视频轨道、编解码与混音 |
| 字幕与图形 | Pillow、固定字体资源 | 字幕排版、画面标注与图形合成 |
| 配乐与音效 | 固定曲库、旁白避让、分轨混音 | 配置背景音乐与音效，保留人声清晰度 |
| 预览与交付 | H.264、libx264、MP4 | 生成预览，逐条核对并下载合格成片 |

<details>
<summary><strong>按需加载的组件与验证范围</strong></summary>

当前语音路径使用本地模型和 CPU 推理。配乐可以复用已有音轨或固定曲库。仓库还包含基于 PyTorch 的离线 ACE 配乐适配器，属于独立验证路径，常规混音无需启动生成模型。

以上是批量规划能力。各项功能能否使用取决于部署配置和当前授权。完整工作台需要单独配置媒体工具、字体、模型、数据库和存储卷。仓库中的开发检查只验证对应的工程范围。

</details>

## 开发指南

### 运行环境

| 范围 | 要求 |
| --- | --- |
| 媒体处理主机 | 64 位 Windows，使用 Windows Job Object 管理子进程 |
| 媒体存储 | 已核验的 NTFS 卷，素材与源码分开存放 |
| 开发与检查 | Git、PowerShell、Python 3.12 独立虚拟环境 |
| 业务服务 | PostgreSQL 16、按角色配置的依赖和本地服务环境 |

<details>
<summary><strong>在现有工作区运行离线检查</strong></summary>

请将仓库克隆到名为 `System_studio_v2` 的目录，在该目录运行检查。仓库与 `experiments`、`runtime`、`evidence`、`backups` 同级。先确认 Python 3.12 虚拟环境位于 `runtime/.venv`。

```powershell
& ..\runtime\.venv\Scripts\python.exe -I -B -X utf8 .\tools\check.py
```

该命令检查工程边界、模块导入和本地测试，不会启动完整工作台。首次配置时，若虚拟环境尚不存在，可用 Python 3.12 执行 `python -I -B -m venv --without-pip ..\runtime\.venv`。数据库隔离验证见 [Core 本地配置](docs/DEV-01.md)。

</details>

<details>
<summary><strong>开发与运行边界</strong></summary>

正式 Python 包在 `src/barlink_studio`。工程与媒体分盘存放，卷标识与相对键由本地配置映射。先核验环境、卷身份和数据库版本，完成启动对账后才可受理任务。迁移需显式执行。凭据、模型、运行数据和媒体留在仓库外。

账号接口使用同源 HTTPS、受保护的会话 Cookie 和写请求校验。普通账号只能访问本人资源。管理员操作需核实身份和目标，账号管理权限不授予媒体访问权。隔离验证与正式运行各自使用独立环境和授权。

</details>

### 工程文档

[RELEASE-04 封存说明](docs/RELEASE-04.md) · [运维源码及模板](docs/RELEASE-04-Ops.md)

[架构设计](docs/R2-A.md) · [素材与草稿](docs/DEV-03.md) · [批次调度](docs/DEV-04.md) · [剪辑规划](docs/DEV-06.md) · [配乐与混音](docs/DEV-07H.md) · [短片预览](docs/DEV-07S.md) · [协作规范](AGENTS.md) · [图标许可](https://github.com/2324-y/AI-Studio-V2/blob/presentation/assets/Lucide-LICENSE.txt)

---

<p align="center"><img width="30" align="absmiddle" alt="" src="https://raw.githubusercontent.com/2324-y/AI-Studio-V2/presentation/assets/studio.png"> <strong>AI Studio</strong><br>一条旁白，多种剪法。</p>

<p align="center"><a href="#studio-top">↑ 返回顶部</a></p>
