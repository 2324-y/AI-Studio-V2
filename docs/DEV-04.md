# DEV-05 可调用接口 · DEV-04 本地版

仅适用于隔离 Core。入口是进程内 WSGI，没有安装 Web 服务。沿用 DEV-02 受保护 Cookie、HTTPS Host、严格写来源与 X-CSRF-Token，不在 URL 或浏览器持久存储中放入令牌。输入使用 UTF-8 JSON，明示 Content-Length，最大 16 KiB。只接受约定字段、字符串和标准小写 UUID，无账号代填、路径、SQL、管理提权、审批、发布或下载入口。

## 受理

1. 通过 /v2/drafts/ 现有接口建草稿、分片、finish、plan，逐旁白核对授权。完成后 POST /v2/batches/review，传 draft。返回 revision、targets 和 review。每项目标含 number、narration、samples、rate、allowed。旁白及授权项以 asset 与 version 绑定。时长按 samples / rate 计算。提交复核值只用于检测输入变化。
2. 用户确认时生成一个 request UUID，POST /v2/batches/submit，传 draft、request、review。只按当前会话账号受理。HTTP 200 返回 batch、number 和 count。number 是固定全局序号，不能当成实时前方等待数。两个账号可以独立使用相同请求键。
3. 丢失响应时原样重放，账号仍有效即可找回回执。不要换键重新提交。收到 stale 刷新草稿和授权，核实后重新确认。conflict 表示同操作键内容不同。busy 表示已有未终结批次，closed 表示本次操作暂不允许。认证失效重新登录后重试原请求。服务错误保持原参数待查询。

## 查询、取消和调度

- 本人 POST /v2/batches/status 传 batch。响应 batch、number、state、position、waiting、targets。position 从 1 开始，终态为空。waiting 取 earlier_batch、retry、resource、verification、stopping、mode、none。每个目标返回 number、state、render_progress、render 和 stages。stages 按 analysis、music、render 列出 state 和 progress。render_progress 反映当前渲染尝试，阶段转换与重试可改变显示。资源占用请独立查询。
- 本人 POST /v2/batches/cancel 传 batch 和本操作自己的 request。200 只确认 cancel_requested 和 batch，需要继续查询至终态。同键可重发。中间排队项可直接终结，已派发项先撤权进入 CANCELLING，再等退出和隔离证明。已登记的有效结果保留原期限。
- 管理员 POST /v2/batches/overview 传空 JSON 对象。响应 mode 与未结单 tasks，仅含 group、batch_state、stage、state、progress、occupied。group 为批次摘要前 16 位，不能当作操作凭证。拒绝管理员读取本人明细或代用户操作。
- 批次状态 QUEUED、RUNNING、CANCELLING、VERIFY。终态 COMPLETE、PARTIAL、FAILED、CANCELLED。目标 WAITING、READY、VERIFIED、REVIEW、CANCELLED、BOOT_CANCELLED、FAILED、ISOLATED。模拟登记只用于核验结单，所有这些值都不授予正式发布和下载资格。请勿将 READY 显示为成片可下载。
- 独立回环适配器仅在 tests 中短时存在。WorkerAPI.handle 由 Core 绑定来源、独立实例凭据与角色。UTF-8 JSON 最多 4096 字节，字段 instance、role、op、data。analysis、music、render 依次按旁白或目标领取。清理不在批次派发队列内。claim 传 request，返回 waiting 或 batch、task、attempt、version、lease、until、budget、window_ms。同一执行者、操作、请求键的成功回执不可变。等待响应未分配执行资格，允许再轮询。
- 其余命令均须 request、task、attempt、version、lease。heartbeat 只报活。progress 加 1 到 99 的递增 progress 及 evidence。finish 加 result（ok 或 failed）及 evidence，返回 recorded。evidence 是 Core 可核对的事实索引，验证由可信适配器提供。结果确认只写执行记录。Worker 无权登记成片、释放资源或改变模式。每次重传使用最初发送时刻，按单调时钟和最后确认的租约、总时限中较早者停工。Core 不可达时禁止新增副作用。进程退出、写入者和资源释放须另行取证。

## 运行、恢复与下一阶段边界

- 显式迁移至 v5。普通启动仅做校验。Core 先 fence 原 epoch，再用新 epoch 和可信 Boot 标识、开机时刻执行 reconcile。未确认周期禁止开放。读回 mode、revision、queue、held、receipts 与 ready。ready 只表示启动核对已登记，实际接单还需 NORMAL、有效会话、真实卷与资源条件。切勿把测试配置或运行时凭据写入页面。
- NORMAL 接单并执行。DRAINING 只继续原队。STOP 撤销活动执行权并保留资源和队列。MAINTENANCE 需确认停稳，升级还须另外排空。恢复不改模式。仅本地可信操作事务可检查修订并切换模式，日常角色无写模式权限。无管理员强开路由。任何模式读取异常均保持关闭。
- 队首有未决项时只允许核实。占用未解除先等待。按执行版本取得退出、写入者和硬件释放证明后由 Core 调用 retire。新 Boot 可逐批 recheck 挂起的目标。首个实际取消时刻加 12 小时保护关联原片，取共享引用最晚值，主动取消不套用。审计和登记继续保留。source_hold 仅返回保护事实。显示清零、撤权和回收为独立动作。
- 外部副作用须在同一受控事务验证当前执行权和模式。effect_allowed 只是前置判断。账单独立核对不得重开批次。已取消、不明版本、权属或 QC 不全、逾期、已交付或可能重复的候选拒绝补充交付。Candidate.reviewable 只定义必要证据，正式交付还需独立的一次性原子登记、原生成时间和原 72 小时期限。本阶段没有对应执行接口。
- 需真实对接的项目包括操作系统进程树和写入者观察、可核验的进度证据、正式卷、发布与下载、成本及删除控制。试验槽位、租约、重试和合成验证值均不能直接作为生产参数。

## 锁和审计

- Core 受理按模式共享锁、账号锁及会话复查、启动代际、事务计数行、草稿、按不可变标识排序的素材、输入快照和目标落库。计数行一直持有到提交或回滚，回滚不消费序号。正式事务前在锁外读取和核对文件，固化时复核版本及对象身份。注销和受理均先锁归属账号。
- Worker 事务按模式、实例防重、启动代际、最早未终结批次、阶段和尝试的顺序校验。取消、登记、结单、启动核对共用批次行串行化。锁后按数据库时钟检查执行权。队列事件按 trace_id、batch_id、task_id、attempt_id、artifact_id、module_name 和 error_code 串联。asset_id 由批次 draft_id 关联不可变 input_refs，未创建项目留空。错误响应只返回短码。
- 进程回执、主动暂停和重启模式由 Core 可信入口管理。transition 仅供受控操作事务使用，调用方须先取得外部授权并提供当前修订。真实模式操作通道、审计身份和生产启用均不属于本地夹具。
