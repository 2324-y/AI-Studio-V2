# DEV-01 本地 Core

仅支持隔离的 PostgreSQL 16 验收实例。正式部署、Web 服务、账号、派发、媒体卷和发布均未启用。无需 Redis、n8n、模型或 GPU。公共契约和四类 Worker 在 R1 轻量环境可单独导入。数据库驱动仅由本地 Core 启动工具按需加载。

## 环境和入口

在仓库根目录运行。已有独立验收环境时将 `$run` 指向对应的运行目录。新建环境时使用 Python 3.12，在外置 runtime 下创建专用 venv，根据当次验收的 requirements.txt 和已核验的四个 wheel 离线重建。不要在 R1 或系统解释器中安装。

```powershell
$python = Join-Path $run '.venv\Scripts\python.exe'
& ..\runtime\.venv\Scripts\python.exe -I -B -X utf8 tools\check.py
'{}' | & $python -I -B -X utf8 tools\run_core.py check
```

第二条检查应以 2 退出，报告 missing_database。成功读取经验证的基础状态时返回 0。每行输出一个 JSON 事件，包括 trace_id、模块、错误码。日志不携带连接配置、底层异常文本或用户内容。

- 通过本地父进程的标准输入管道传入首行 UTF-8 JSON，最多 8192 字节。生产凭据不可复用。不得在命令行参数、环境变量、源码或日志中放口令。交互终端无管道时按缺配置处理。
- 顶层只接收 database 和可选 media_volume_id。database 仅含 instance、port 和 password。实例名须为 bl01_ 加 24 位小写十六进制随机串，端口为本次绑定的回环端口，短期口令只经管道传入。拒绝 PG 前缀环境设置。只连 IPv4 回环，数据库名与 cluster_name 必须等于 instance。调用前还要从外部核验 Docker 所有权、网络和端口。名称检查单独不足以确认目标。
- `migrate` 使用独立的 studio_migrate 非超级用户。仅新建空白实例的 studio 模式，事务锁内建立两个表，记录版本、DDL 摘要及 STOP 第 1 版。预先提供无 DDL 权限的 studio_reader。已有模式仅核验，不回填、不修复、不恢复接单。DDL 权限不交给普通运行入口。
- `check` 以 studio_reader 执行只读事务并退出。`start` 在同样核验通过后留在前台，释放数据库连接，等待父进程下一行 stop 或 EOF，收到未知命令则拒绝并退出。无监听、轮询或模式修改接口。重启以数据库事实为准。健康是该次检查的快照，业务持续关闭，资源未评估，配置卷名仅表示未核验。
- 当前接入和迁移均为本地开发用途。首次安装以后升级、受限模式写入、并发排空、备份及回退另验。运行模式试验通过隔离夹具准备不同快照，不给正常入口增加改状态权限。

## 视觉契约与回归

Core 的 check_pair 只从可信上下文获取当前计划、逐项授权和证据索引。请求方仅提供版本化请求和引用 ID。DEV-01 没有生产证据签发器、发布入口或自动裁切能力。review_pair 是纯逻辑判断。传入对象自身不携带任何授权。OBSERVATION 仅描述证据类型。测试模拟正向路径也不会得到发布资格。

Selection 中 source 和 mapping 来自 Core 核认可追溯的原始显示帧映射，frames 表达合并后的半开区间集合，须含变速、代理和转场实际贡献。相同源的交叠先拒绝。成对结果按有序双侧范围和完整版本绑定，换序须独立配对。只有明确的同范围、双侧实检与排除依据同时满足才能判 DISTINCT。旧计划、无结果、缺依据及未决不能用。检查具体一对不等于已核对整批。后续在 K1、K2 和业务事务中验证完整集合、占用与执行资格。

标准库回归在 tests/test_core.py 和 tests/test_visual.py。真实 PostgreSQL 回归在 tests/pg_scenarios.py，须由外部本轮专属夹具提供 admin、launch、reader_denials 和 record。会注入未知版本和故障，只允许一次性独立空库。禁止在任何已有业务库执行。原 R1 检查入口只执行离线测试。
