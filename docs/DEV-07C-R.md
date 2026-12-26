# DEV-07C-R · 视觉证据来源与按需调用边界

适用于隔离分析和复检。沿用 DEV-06、DEV-07C 的输入与安全限制。未提供观察服务、客户端写入口或发布资格。

## 原格式

cut_contract.observations 在共同入口检查来源。display-observations.1 只能带空关系表，不能靠改写来源获得资格。fixed-observations.1 继续限可信编号夹具，test 和 truth 只用于隔离。无论新编译还是直接消费既有描述符与计划，都先检查可信观测。旧版不合格计划不得再用。K1 保留独立实现。

## 请求

finecut.visual_requests(scope, raw, limit=...) 只读运行原规划，在当前缺口按原顺序返回 ReviewBatch。旧 visual_workset 仍只是可能缺失的键。每次试选只记录遇到的第一个实际未决关系。已有直接冲突或取材不足无需送检。改切点后按本次重算的前镜取证，替换、回退和完整计划不会携带失效请求。

- trials 以试选为单位。VisualTrial 的 candidate 是当次尝试的一侧，左右按 option 排序，关联的目标、速度、前借、版本、内容和映射同步排序。按 assemble_menu 的同一份回查表找局部标签。目标和原始贡献均为左闭右开。contribution 表示含前借的目标段，request 中 Frames 为实际取用的唯一原始展示索引区间集合。保留离散空洞。驻留不增加占用。
- 只允许在同一可信执行上下文、同一快照、同一规范观测、同一候选和同一实际贡献下讨论同一请求。重规划后按完整 VisualTrial 比对。键只供归组，裸 VisualRequest 不含切点与快照。即使某次两者选帧相同，转场、快照或观测变化也要重新核验。显示观测标为 unconfigured，未选择算法。将来接入需另行验证算法和预处理版本、实测覆盖、有效排除依据、review_pair 和独立 K1。
- missing 表示暂无直接关系。new_keys 按出现顺序去重，只列这一类。timeout、not_ready、failed、unknown、insufficient、match_outside、contradictory 保留未决原因。已有未决记录不自动覆盖或反复提交。上游限制补证轮次，少量取证后用新观测重规划，检查 gap、reason 和 truncated。空列表不表示完成。无缺口仍需编译、独立 K1 和执行资格检查。
- limit 为 1 到 12000 个方案，借帧和直切各计一次。还受规划尝试、20000 键余量、规范字节上限约束。truncated 仅描述请求前缀，规划耗尽另报 review_budget。不能将截断或未决断言为素材不足。无全量配对、自动重试和缓存。

## 时长

workers.analysis.shot_windows 使用当前素材逐展示帧亮度变化量、带排他尾界的时间表和本镜需要的 30 fps 帧数。按动作切点内完整时幅筛选，返回切点、原规则前 20 项和截断前数量。原 motion_windows 仍按给定有理时长向上取整并调用同一实现。独立时长的候选表不能叠加扩大每源预算。保留时钟余量，转场前借和实际切点仍逐镜检查。未改变旁白、打分或默认排序。

运行 README 中的离线检查。test_visual_requests 含独立历史包重构、K1 和渲染准备、混合证据、离散映射、逐轮补证与时长负向测试。production=false，K2=pending。
