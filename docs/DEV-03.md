# DEV-03 本地使用及交接

仅 Core 装配。迁移角色显式按版本 1、2、3 执行，旧摘要保持原值。第三版在六表基础上增加 volumes、drafts、uploads、objects、snapshots、input_refs。使用只读健康检查和最小业务授权，模式锁通过限定函数取得。默认 STOP，无授权业务监听。离线命令见 README。真实集成须在隔离验收驱动下运行 tests/pg_storage.py、storage_a.py、storage_b.py、storage_c.py，禁止给这些夹具传入持久库。

## 配置与边界

本轮仅有受信测试卷绑定。由实验驱动预先验证独立物理盘、GPT 分区、卷 GUID、NTFS 和挂载关系，普通令牌独占建根并保存外部期望值。volume.TestVolume 仅接受测试用途和对应根，文件读写再核对设备、卷、目录和标记，拒绝路径输入、重解析点及不明对象。正式配置尚未接入。没有成功验卷、没有显式字节预算或非 NORMAL 时不开放新上传。依赖丢失保留登记等待对账，禁止回退。真实 Windows 身份隔离另验。

Core 组装 Drafts、受信数据库连接工厂、验卷适配、显式 Limits 和本地 Probe，交给 DraftAPI(service, origin)。同一文件系统共享预留锁，分片加合并从两份文件峰值起算，落盘确认后扣减待写量。替换旧件在新版本验证前保持有效。正式单项及批量上限待 EXP-04。测试数据不代表建议配置。

## 进程内 WSGI

沿用认证 Cookie、固定 HTTPS 来源和 X-CSRF-Token，每次核实当前账号与具体草稿。路径前缀 /v2/drafts/。除 chunk 外使用 POST UTF-8 JSON，最大 256 KiB，键集必须精确，标识为标准小写 UUID。

| 操作 | 字段与约束 |
|---|---|
| create / view / edit / remove | 空对象 / draft / draft、title / draft、versions 数组，整组核验 |
| open | draft、request、role、suffix、size、checksum、replaces。新增时 replaces 为 null，替换传旧版本 |
| progress / finish / cancel | draft、upload。响应丢失先查已确认偏移或完成登记 |
| chunk | PUT application/octet-stream，声明 Content-Length、X-Draft、X-Upload、X-Offset、X-SHA256。按确认偏移和块长发送 |
| plan | draft、plan。plan 包含 count、groups、rules。组含 voices 和 visuals 版本列表。每条规则含 voice、add、exclude，先并集再排除，空池拒绝 |
| preview | draft。仅返回修订和目标，不对外提供固化、接单或下载 |

VISUAL 接收 mp4、png、jpg、jpeg。NARRATION、REFERENCE、BGM、SFX 接收 wav、flac、mp3，单音轨，实际视频轨拒绝，attached_pic 仅作封面。按解码样本计时并交叉核验时间轴，MP3 有明确跳过及尾填充证据才扣减。旁白当前含 60 秒。只按旁白确定目标，单条可生成 1 至 20 个目标，多条一一对应，画面最多 100 个。这里只固化输入，尚无分镜生成。

## 一致性与恢复

长正文、哈希、解码位于短事务之外。WRITING 不能提前回收，失联需由受信执行器给出退出证明，reconcile_exit 受限对账。VALID、INVALID、DELETING、DELETED 分别记录结果和删除进度。草稿与会话各计 12 小时，只有有效活动刷新草稿，已受理输入无论排队多久均受保护。启动取消原片从首次确认另计 12 小时，生产终态普通无保护临时物一小时内处理。仅提供资格和受限移交，不起清理服务，STOP 不新授删除权。

submission.preview 在两次短事务中重建并在中间核验全文件摘要。studio.input.v1 快照包含账号、草稿和模式修订、资产版本与 SHA-256、采样数与采样率、目标和最终授权。资产按 asset_id、版本排序，池按版本排序，JSON 键排序、紧凑 UTF-8、禁用非有限数，字节 SHA-256 仅校验一致性。锁序为模式、账号及会话、草稿、按资产排序的版本、对象。替换、撤权、编辑、到期、状态或文件身份变化须重验。

DEV-04 在自己的受理事务内核验模式、幂等键与账号名额，调用 freeze(db, service, token, draft, expected) 重建并比较受信 Preview，写入不可变快照、引用及受理态，同事务分配 FIFO 序号。任何失败整笔回滚。禁止从客户端摘要重构授权。事务外预览不冻结、不占位。
