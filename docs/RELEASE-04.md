# RELEASE-04 工程封存说明

项目结束于营业现场验证准备阶段。封存保留原声剪辑路径、历史工程说明、自动化测试和运维实现。剩余联合验收及正式营业计划已取消。这里的工程版本不具备生产运行授权。

## 已验证的范围

- 受限环境曾完成百素材、单旁白多版本和多旁白多目标两组交付。两账号受限实测覆盖真实上传、制作、保存、停启保全、跨代领取、唯一结算及实删核销。
- 缓存按解码所需前缀计费。领取渲染前，只允许在无候选、无写入、无尝试、资源隔离明确且计划一致时拒绝确实超额的目标。已验证真实隔离数据库中第一目标拒绝后，同批后续目标及下批可以继续领取、释放和终结。该项测试的媒体与正常完成证明使用夹具。
- 修订保留原速取样、字幕断页、未质检候选的失败隔离、动态普通用户卷权限、受保护的许可绑定、审批分离、容量预留、监护样本复核和日终停派。未决状态不得作成功处理。
- 原始范围内的独立复核不能替代新版本的生产批准。未完成营业版联合交付、正式管理员独立启停和异常恢复、新目标独立质检、长期稳定性及全员开放。生产 K2 仍待批准。历史未知项没有追补为通过。配乐、图形和音效扩展未作为本版交付承诺。

## 工程边界

- `src/barlink_studio`、`tools`、`web`、`tests` 沿用工程结构。缓存规划与执行分别见 `cache_plan.py`、`live_plan.py`、`live_picture.py`、`live_batch.py`，失败隔离和历史占用见 `closure.py` 与 `cut_bridge.py`。
- 账号目录、受限路径及办公工作台沿用通用模式。仅为特定二机验收使用的额外注册模式、订单编号、固定等待、临时恢复例外、授权编号和使用者名单均不归档至通用工程。真实站点批准和原库历史引用须由可信外部来源提供。
- 管理员工具及控制器边界见 [运维源码及模板](RELEASE-04-Ops.md)。保留核验逻辑，未携带运行环境、私有装配、注册凭据、证书、现场网络策略或原始证据。原有数据库与卷须单独管理。Git 只能恢复源码。
- 公开版保留既有架构记录和开发文档，已移除内部提交引用并同步更新文档校验值。历史文档中的进度、设计方案和演练说明不构成部署许可。首页的合成演示和配图保存在本仓库的 `presentation` 分支。

## 只恢复工程与测试

在新工作目录检出公开仓库的 `main` 分支。保留 `System_studio_v2` 这个本地目录名，以便运行工程检查。

```powershell
git clone --single-branch --branch main https://github.com/2324-y/AI-Studio-V2.git System_studio_v2
git -C System_studio_v2 rev-parse HEAD
git -C System_studio_v2 rev-parse 'HEAD^{tree}'
git -C System_studio_v2 fsck --full
```

按 [README](../README.md) 使用 Python 3.12。工作区需包含与仓库同级的空目录 `runtime`、`experiments`、`evidence`、`backups`。这些是检查程序要求的目录结构。请在新目录创建无包隔离解释器，切换至仓库根目录执行离线检查。无需启动数据库、工作台、浏览器或媒体作业。

```powershell
python -I -B -m venv --without-pip runtime\.venv
Set-Location -LiteralPath .\System_studio_v2
& ..\runtime\.venv\Scripts\python.exe -I -B -X utf8 .\tools\check.py
```
