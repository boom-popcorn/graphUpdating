# 海上时空知识图谱自动更新系统

本项目实现一个基于动态本体和规则驱动协作流程的海上时空知识图谱更新原型。系统融合 AIS、雷达和文本证据，识别目标状态与行为，生成并校验更新计划，再以事务方式写入图谱并保留证据来源。项目提供案例回放、实时流式处理、图谱持久化、可视化查询和人工复核入口。

内置案例以船舶 `V-017` 在敏感海域 `A-03` 的活动为例。系统给出的事件、威胁评估及本地告警都是待人工复核的候选结论。

## 核心流程

```text
AIS / 雷达 / 文本证据
        ↓
语义感知：实体、行为、时间与证据对齐
        ↓
本体管理：生成候选模式 → HermiT 一致性校验 → 发布版本
        ↓
规则规划：生成更新计划 → 类型、关系、时序、来源与影响校验
        ↓
事务执行：登记证据 → 保留历史状态 → 更新状态、事件和关系
        ↓
查询展示与人工复核
```

| 能力 | 说明 |
| --- | --- |
| 多源证据融合 | 关联轨迹、身份、通信和文本报告；保留原文及字符区间 |
| 本体版本管理 | 管理类、属性、关系、规则和历史版本，使用 HermiT 校验一致性 |
| 更新计划校验 | 检查对象类型、关系范围、时序、证据来源及更新影响范围 |
| 事务与幂等 | 业务图谱、证据、审计和计划记录在事务中提交；失败时回滚 |
| 多种存储方式 | 支持内存、嵌入式 Jena TDB2 和 Fuseki 共享数据库 |
| 实时流式处理 | 支持模拟消息与 Redis Streams，按船舶和事件时间分窗并记录延迟 |
| 前端展示 | 提供业务回放、流式观测、图谱查询、本体演化及复核页面 |

Python Harness 负责调度语义感知、规划、行动执行及一致性检查。Python 实现业务规则匹配；HermiT 用于 OWL 本体一致性校验，SWRL 表达用于描述规则语义。持久化图谱通过 Apache Jena 管理，MCP stdio 工具用于应用与存储服务之间的执行调用。

## 环境与构建

| 组件 | 用途 |
| --- | --- |
| Python 3.10+ | 服务、命令行、实时流式处理和测试 |
| JDK 17 | 运行 HermiT、Jena 和 Fuseki |
| Maven | 构建 Java 桥接程序及获取依赖 |
| PowerShell | 执行构建与启动脚本 |
| 现代浏览器 | 查看演示、图谱和本体 |
| Redis 与 redis-py（可选） | Redis Streams 数据接入 |

网页使用原生 HTML、CSS 和 JavaScript，无需 Node.js 构建。图谱和本体网络视图依赖 `unpkg.com` 上的 vis-network，使用时需要能够访问该 CDN。首次 Maven 构建需要联网；依赖缓存在项目 `.m2repo/` 中。Jena / Fuseki 使用 5.1.0。

在项目根目录配置 Java 并构建：

```powershell
cd D:\HZAU\KG\code\code0
$env:JAVA_HOME = 'C:\Program Files\Java\jdk-17'
$env:JAVA = Join-Path $env:JAVA_HOME 'bin\java.exe'
$env:PATH = (Join-Path $env:JAVA_HOME 'bin') + ';' + $env:PATH
.\hermit\build.ps1
.\jena\build.ps1
```

构建产物是 `hermit/target/hermit-validator.jar` 和 `jena/target/jena-store.jar`。源码未变且已有可用 JAR 时可跳过构建。Redis 接入另需安装可选依赖：

```powershell
python -m pip install -r requirements-stream.txt
```

本 README 中的 PowerShell 命令均从项目根目录执行。环境变量仅对设置它的终端及其子进程生效。

## 快速开始

### 启动业务回放页面

在终端 A 执行：

```powershell
cd D:\HZAU\KG\code\code0
$env:JAVA_HOME = 'C:\Program Files\Java\jdk-17'
$env:JAVA = Join-Path $env:JAVA_HOME 'bin\java.exe'
Remove-Item Env:MARITIME_DATASET_DIR -ErrorAction SilentlyContinue
Remove-Item Env:MARITIME_FUSEKI_URL -ErrorAction SilentlyContinue
$env:MARITIME_STREAM_OUTPUT = 'D:\HZAU\KG\code\code0\reports\demo-01'
.\web\start_demo.ps1
```

打开 [业务回放页面](http://127.0.0.1:8765/)，确认 DeepSeek token 费用后点击“运行闭环 · 真跑”。本轮会生成候选本体和计划并等待人工审核；批准发布、图谱提交和反馈完成后，可按事件流回放实际过程。

该网页路径使用本轮运行目录的本地图谱快照，不会自动写入 Fuseki/Jena，也不需要启动 Redis。

### 启动实时模拟

保持终端 A 运行，另开终端 B：

```powershell
cd D:\HZAU\KG\code\code0
$env:JAVA = 'C:\Program Files\Java\jdk-17\bin\java.exe'
python run_stream.py simulate --duration 60 --rate 30 --subjects 3 --window-seconds 10 --slide-seconds 2 --lateness-seconds 1 --state-dir storage\demo-01 --output-dir reports\demo-01
```

在浏览器打开 [实时流式视图](http://127.0.0.1:8765/#stream)，观察消息、窗口、延迟和本体后台状态。网页服务的 `MARITIME_STREAM_OUTPUT` 与流式任务的 `--output-dir` 应指向同一目录。

模拟器按真实时钟生成 AIS、雷达和文本消息，`--rate` 是所有船舶合计的每秒消息数。消息是模拟数据；感知、校验和图谱更新流程实际执行。到达 `--duration` 后停止生成，并等待尾部窗口自然超时和排空，因此总运行时间可能超过该参数值。

重复演示时使用新的 `state-dir` 和 `output-dir`，并将网页服务绑定到相同的新报告目录。修改网页服务环境变量后需重启该服务。结束网页服务时在其终端按 `Ctrl+C`。

## 网页功能

网页的“本体演化轨迹”页签展示同一轮运行中的真实模型输出、HermiT 检查、人工决定、本体发布、图谱计划和演化反馈。审核前计划只暂存，批准后才发布和执行。具体操作与恢复步骤见 [前端网页操作指南](docs/前端网页操作指南.md)；网页右上角也可打开可打印指南。

### 业务回放

业务回放按当前运行事件和产物逐步展示过程。候选提案、已发布本体和已提交图谱更新分别显示；历史说明性资料不会代替本轮产物。所有浏览器客户端共享同一个当前运行会话。

### 实时流式

流式视图只读流式任务写出的状态和报告，不会启动或停止后台任务，每秒轮询一次。页面上的“暂停刷新”仅暂停显示；“立即刷新”读取一次最新状态。

| 模块 | 展示内容 |
| --- | --- |
| 验收条 | 接收数、提交窗口数、首次提交 P95、在途消息和派生回补状态 |
| 实时消息 | 入口收到的来源、事件时间、船号和消息 ID |
| 窗口分拣带 | 收集、排队、处理中和已提交的窗口状态 |
| 延迟仪表 | 消息首次提交 P95，以及每窗最大提交延迟折线和 10 秒参考线 |
| 后台本体状态 | 已发布版本、本体任务耗时及派生回补状态 |

历史报告会标记为历史数据，不伪造入口消息；超过 5 秒没有状态更新时提示状态中断。运行时的 P95 是暂时统计，需等待任务排空后再看最终验收结论。折线显示每窗最大延迟，与首次提交 P95 口径不同，定义见“延迟指标与性能验收”。

## 案例命令行

### 内置案例

```powershell
python run_demo.py
python run_demo.py --texts data\texts_R001.json
python run_demo.py --scenario disguised
python run_demo.py --scenario insufficient
```

不传 `--dataset-dir` 时使用内存图谱，每次从初始数据开始。

| 案例 | 内容 |
| --- | --- |
| 默认观测 | 识别敏感海域内的持续小范围活动 |
| 默认观测与文本 | 融合轨迹和文本证据 |
| `disguised` | 多类子事件聚合、威胁评估和本地候选告警 |
| `insufficient` | 证据不足对照案例，不触发高等级告警 |

自定义输入可参考 `data/observations_R001.json` 和 `data/texts_R001.json`。文本文件的 `roundId` 必须与观测输入一致。自定义案例要运行威胁聚合时设置 `enableThreatAssessment: true`。

### 参数和异常模式

| 参数 | 说明 |
| --- | --- |
| `--input` | 自定义观测 JSON；不能与 `--scenario` 同时使用 |
| `--texts` | 文本证据 JSON |
| `--scenario` | `disguised` 或 `insufficient` |
| `--mode` | 案例执行模式，默认 `standard` |
| `--dataset-dir` | 使用持久化 Jena TDB2 与 MCP 执行工具 |
| `--ontology-dir` | 指定本体版本来源；单独使用不恢复历史图谱 |
| `--output-dir` | 指定报告目录 |

| 模式 | 预期结果 |
| --- | --- |
| `standard` | 正常提交，`COMMITTED` |
| `ontology_conflict` | 候选本体被拒，`REJECTED`，不写图谱 |
| `plan_rejected` | 错误计划被拦截，修复并重新校验后提交 |
| `execution_rollback` | 执行故障，`EXECUTION_FAILED`，图谱事务回滚 |

例如：`python run_demo.py --mode execution_rollback`。业务流程失败可能仍返回进程退出码 0，应检查报告状态；基础设施故障或计划冲突会抛出异常。

固定案例会复用实体和轮次标识。切换持久化案例、异常模式或重新进行首次运行时，应使用独立数据目录，避免计划编号或证据 ID 冲突。

## 实时流式处理

### 入口模式

| 命令模式 | 用途 |
| --- | --- |
| `simulate` | 实时生成模拟消息并在本地消费 |
| `produce` | 向 Redis Stream 写入模拟消息 |
| `consume` | 从 Redis Streams 读取消息并更新图谱 |

Redis 模式需要可连接的 Redis Streams 服务，并安装 `requirements-stream.txt`。先启动消费者，再从另一个终端启动生产器：

```powershell
# 消费者持续运行；Ctrl+C 停止
python run_stream.py consume --redis-url redis://127.0.0.1:6379/0 --stream maritime:events-01 --consumer local-1 --slide-seconds 2 --dataset-dir storage\redis-01 --output-dir reports\redis-01

# 生产器：总计30条/秒，运行60秒，3艘船
python run_stream.py produce --redis-url redis://127.0.0.1:6379/0 --stream maritime:events-01 --duration 60 --rate 30 --subjects 3
```

### Redis 消息格式

每个 Redis Entry 使用名为 `event` 的字段，字段值为 JSON 字符串：

```json
{
  "id": "AIS-V017-0001",
  "timestamp": "2026-12-07T10:00:01+08:00",
  "source": "AIS",
  "subject": "V-017",
  "payload": {
    "speedKn": 0.8,
    "segmentDistanceNm": 0.001,
    "confidence": 0.95
  }
}
```

`timestamp`、`source`、`subject` 和 `payload` 为必需字段；时间戳需包含时区。`source` 为 `AIS`、`Radar` 或 `Text`。轨迹数值须非负且有限，置信度为 `[0, 1]`，缺省为 `0.95`。业务 `id` 可选；省略时消费者使用 Redis Entry ID，同一 ID 重用时消息内容需一致。

文本消息的 `payload` 示例：

```json
{
  "source": "VHFTranscript",
  "rawText": "呼叫3次，均无应答。",
  "confidence": 0.94
}
```

支持的文本来源包括 `AISStatic`、`VesselRegistry`、`EOAnnotation`、`DutyLog`、`VHFTranscript`、`CommunicationMonitor` 和 `PublicReport`。`span` 可省略，默认表示全文。实际设备适配器可按相同结构写入同一 Stream。

### 流式参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--duration` | 模拟/生产30秒；消费持续运行 | 消费到期后停止读取新消息，继续自然排空已接收窗口 |
| `--rate` | `20` | 生产消息合计速率，条/秒 |
| `--subjects` | `1` | 模拟船舶数量 |
| `--window-seconds` | `10` | 事件时间窗口长度 |
| `--slide-seconds` | 等于窗口长度 | 滑动步长；窗口长度须为步长整数倍，最多100重叠 |
| `--lateness-seconds` | `1` | 水位线乱序容忍和空闲超时宽限 |
| `--behavior-idle-seconds` | `30` | 轨迹观测超过该间隔后重置低速行为段 |
| `--enable-threat` | 关闭 | 使用已有 R7–R9；轨迹模式由上游提供 |
| `--max-events` | `10000` | 在途消息缓冲上限 |
| `--max-pending` | `8` | 图谱工作线程的在途窗口上限 |
| `--area` | `A-03` | 当前处理的敏感区域 |
| `--state-dir` | `storage/stream-local` | 内存模式的本体和图谱检查点目录 |
| `--dataset-dir` | 未设置 | Jena / Fuseki 数据目录；设置时覆盖流式状态目录 |
| `--output-dir` | `reports/stream-local` | 流式指标与报告目录 |
| `--redis-url` | `redis://127.0.0.1:6379/0` | Redis 服务地址 |
| `--stream` / `--group` / `--consumer` | `maritime:events` / `kg-update` / `local-1` | Stream、消费组和消费者名 |

### 时间窗口、行为段与回补

窗口是 UTC 事件时间半开区间 `[start, end)`，按 `subject` 分组，每艘船独立推进水位线。窗口终点不大于水位线，或到达空闲截止时间时触发处理。空闲截止时间从最后一条消息到达的单调时间起算，并随后续消息延后，不会被早到窗口的事件时间提前缩短。已封窗的迟到消息会被记录并隔离。

`10秒窗口 + 2秒步长` 是重叠滑窗，同一消息可参与多个窗口。感知只处理当前窗口增量；稀疏 AIS、雷达或纯文本窗口均可执行，纯文本窗口不关闭船舶状态。图谱写入通过单线程顺序执行。

低速行为段按船舶累计，使用 `lastEventTs` 过滤已处理观测，避免重叠窗口重复累计。AIS 优先、雷达回退；高速、敏感区或速度阈值变化、区域变化、来源切换或观测空闲超时会重新起段。行为段满足已发布的 R2/R3、累计时间达到600秒且航程小于0.5海里时触发一次 R3，同段后续窗口不重复告警。静态案例仍使用严格大于600秒的条件。行为状态保存于内存和 `stream_runtime/behavior.json`，不作为 TDB2 中的独立计时状态。

初始本体 `ontology/00/` 只包含基础模式及 R1；文本模式及 R4–R6 在首次出现文本证据时生成扩展。尚未发布的新模式先保留原始证据和文本事实，并标记派生状态；新本体通过 HermiT 校验发布后，由同一个图谱 writer 的低优先级任务回补派生事件和关系。回补计划带本体版本、可幂等重放，不重建或关闭历史状态。失败时保留待回补状态并记录结果。

### 消费确认与运行边界

消费者先读取同名 consumer 的 pending，再读取新消息；达到缓冲上限时暂停读取。消息涉及的全部窗口成功提交后才执行 `XACK`。坏消息和迟到消息先写入 `<stream>:dead` 再确认；执行失败会保留 pending 并停止消费。内存模式在确认前保存 `stream_graph.json`。

同一 Stream、数据目录和窗口配置应使用单个消费者，并在重启时保持 consumer 名称一致。轮次准备日志和行为快照支持已交给 writer 的工作恢复；完整的未封窗消息检查点和跨消费者恢复协调尚未实现，因此不能将当前模式视为生产级 exactly-once。已提交窗口相同内容幂等重放，不同内容会拒绝。

有限时长的 `consume --duration` 到期后停止读取新消息，继续按自然超时关闭窗口、提交任务并确认；实际总时长可能超过设定值。`Ctrl+C` 或执行异常时，不会强制提前提交未完成窗口。

## 图谱存储与查询

### 后端模式

| 模式 | 设置 | 用途 |
| --- | --- | --- |
| 内存 | 不传 `--dataset-dir`；网页不设置 `MARITIME_DATASET_DIR` | 案例演示；流式模式另写 JSON 检查点 |
| 嵌入式 TDB2 | 设置数据目录，不设置 `MARITIME_FUSEKI_URL` | 本地持久化及顺序查询 |
| Fuseki + TDB2 | 同时设置数据目录和 `MARITIME_FUSEKI_URL` | 命令行与网页共享数据库 |

**TDB2 目录同一时刻只能由一个 Java 进程持有。** 流式模式会复用常驻 MCP/Jena 进程；运行时不要让另一个嵌入式进程打开同一目录。共享访问使用 Fuseki。

### 启动 Fuseki 与查询

```powershell
.\jena\start_fuseki.ps1 -DatasetDir .\storage\fuseki-01 -Port 3030
```

首次使用新目录时会导入初始图谱和缺失的初始本体文件，已存在数据会保留。在另一个已配置 Java 的终端连接 Fuseki：

```powershell
$env:JAVA = 'C:\Program Files\Java\jdk-17\bin\java.exe'
$env:MARITIME_FUSEKI_URL = 'http://localhost:3030'
python run_demo.py --scenario disguised --dataset-dir storage\fuseki-01 --output-dir reports\fuseki-01
python -m mvp.query_graph --dataset-dir storage\fuseki-01 --vessel V-017
python -m mvp.query_graph --dataset-dir storage\fuseki-01 --subgraph E-017
```

网页需要连接同一数据库时，在网页服务终端设置 `MARITIME_FUSEKI_URL` 和 `MARITIME_DATASET_DIR`，且目录需与 Fuseki 挂载目录一致。不要让不同案例直接写入共用固定编号的图谱目录。

| 页面 | 地址 |
| --- | --- |
| 图谱和 SPARQL 查询 | [http://localhost:3030/](http://localhost:3030/) |
| 本体演化视图 | [http://localhost:3030/ontology_viewer.html](http://localhost:3030/ontology_viewer.html) |

更新后需在页面手动重新加载图谱或本体版本。业务命名图的完整查询示例：

```sparql
SELECT ?s ?p ?o
WHERE {
  GRAPH <urn:maritime:data> { ?s ?p ?o }
}
```

页面预设查询可能含 `LIMIT 200`。独立使用本体页面时可从项目根目录运行 `python -m http.server 8080 --bind 127.0.0.1`，访问 `http://localhost:8080/ontology_viewer.html`。此方式读取固定的 `storage/fuseki-demo/ontology/`，目录不可用时回退到初始本体；查看其他数据库目录使用对应 Fuseki 页面。

### 图谱与事务

业务命名空间为 `https://example.org/maritime#`。

| 命名图 | 内容 |
| --- | --- |
| `urn:maritime:data` | 实体、类型、关系、时间及证据链接 |
| `urn:maritime:commits` | 提交审计与计划记录 |
| `urn:maritime:metadata` | 完整 JSON 快照及相关元数据 |

业务 RDF 差量、快照、审计和幂等记录在原生事务中提交，失败时整体回滚。Fuseki 写入会比较预期快照；若数据已变化，返回 HTTP 409，调用方需重新读取并规划。计划编号与写入摘要用于幂等检查：相同计划重放不会重复写入，同编号不同内容会拒绝。

本体发布与图谱事务是独立阶段，图谱回滚不会撤销已发布本体。备份时应同时保存数据库、本体版本和流式运行状态。

## 本体、规则与人工复核

本体初始版本位于 `ontology/00/`。案例模式下，每轮按观测提案、HermiT 一致性检查、发布、规划和执行顺序处理。流式模式使用最近发布的不可变本体，后台仅在发现未声明类、属性或规则时运行演化；模式不变时不重复校验。后台校验失败会记录结果并保留旧版本。

| 规则 | 识别或聚合内容 |
| --- | --- |
| R1–R3 | 低速状态、敏感区风险及持续小范围活动 |
| R4 | 船舶身份信息矛盾 |
| R5 | VHF 无响应和频繁加密通信 |
| R6 | 报告来源的支持证据 |
| R7 | 上游提供的轨迹行为标注 |
| R8 | 多类子事件聚合及威胁评估 |
| R9 | 静默、无响应与加密外联的组合风险 |

`ThreatAssessment` 以 `hasSubEvent` 关联子事件。评估置信度取相关子事件和证据置信度的最小值；是否形成高等级评估还取决于敏感区域、必需子事件和最低置信度条件。

文本在案例模式中按船舶和 AIS 时间窗对齐，默认容差为 ±120 秒；流式模式按窗口对齐。原文区间使用 Unicode 字符索引 `[start, end)`。证据和来源保留在报告和图谱中以支持追溯。

事件复核状态为 `pending`、`confirmed`、`rejected`；本体专家评审状态为 `pending`、`approved`、`rejected`。人工复核不自动训练模型或调整规则。HermiT 校验通过不代表专家批准；专家拒绝也不会自动删除已发布本体或已有事件。

## 本体演化闭环

网页唯一的在线更新入口从 `data/observations_disguised.json` 和 `data/texts_R001.json` 读取真实输入。DeepSeek 角色依次完成语义感知、候选本体演化和候选版本规划；同一个 `proposalId` 贯穿模型生成、JSON Schema、引用检查、HermiT、一致性计划校验、人工审核、发布和图谱写入。

审核前的计划只进入本轮运行目录的暂存区。批准后才发布候选本体并按已发布版本复核、执行计划；驳回则不发布、不执行候选计划。审核决定随后触发一轮模型反馈，反馈候选保持待审，不会自动发布。

启动、人工审核、恢复和产物说明见 [前端网页操作指南](docs/前端网页操作指南.md) 与 [本体演化轨迹网页说明](docs/本体演化轨迹网页说明.md)。

```powershell
python -m pip install -r requirements-evolution.txt
.\web\start_demo.ps1
```

打开 `http://127.0.0.1:8765`，点击“运行闭环 · 真跑”。每次运行都会产生真实模型请求并按 token 计费；缺少模型配置时系统直接失败，不使用离线夹具。

## 配置与接口

### 环境变量

| 变量 | 用途 |
| --- | --- |
| `JAVA_HOME` / `JAVA` | JDK 目录和 Java 可执行文件路径 |
| `MARITIME_FUSEKI_URL` | Fuseki 服务地址；未设置时使用嵌入式 TDB2 |
| `MARITIME_DATASET_DIR` | 网页回放使用的持久化目录 |
| `MARITIME_DEMO_PORT` | 网页服务端口，默认 `8765` |
| `MARITIME_STREAM_OUTPUT` | 网页流式视图读取的报告目录，默认 `reports/stream-local` |

网页相对报告目录以项目根目录解析。修改环境变量后需重启相应服务。Fuseki 端口通过启动脚本 `-Port` 配置，默认 `3030`。

### 演示 HTTP API

服务默认地址为 `http://127.0.0.1:8765`。

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/health` | 检查网页服务及 HermiT JAR 是否存在，不代表完整执行链路已通过 |
| `GET /api/stream-metrics` | 只读返回汇总、最近窗口、消息、活动窗口、本体状态、配置及会话状态 |
| `POST /api/run` | 启动真实 V-017 多智能体更新；需要 `caseId=narrative` 和 `confirmedCost=true` |
| `POST /api/runs/<runId>/review` | 封存当前本体提案的人工作用；决定只能提交一次 |
| `GET /api/runs/current` | 读取当前会话状态 |
| `GET /api/runs/<runId>/events` | 分页读取本轮事件流 |
| `GET /api/runs/<runId>/lanes` | 读取提案、审核状态和暂存计划 |
| `GET /api/runs/<runId>/business` | 读取本轮业务快照和实际图谱差异 |

参数错误返回 400；已有任务冲突或阶段尚未就绪返回 409；基础设施错误返回 500。系统不提供独立的 fixture、scenario 或任意 proposal 提交 API。

### Fuseki HTTP API

| 方法与路径 | 用途 |
| --- | --- |
| `POST /maritime/query` | SPARQL 查询 |
| `GET /api/snapshot` | 读取图谱快照和数据目录信息 |
| `POST /api/snapshot` | 使用 `expected` / `document` 比较并事务提交快照 |
| `GET /api/ontology/` | 获取实际本体版本列表 |
| `GET /api/ontology/<version>` | 获取指定本体版本 JSON |

### MCP stdio

```powershell
python -m mvp.mcp_server --dataset-dir storage\fuseki-01
```

内置客户端会自动启动和管理 MCP 子进程；独立启动可用于外部工具集成。访问 Fuseki 时，服务进程还需继承 `MARITIME_FUSEKI_URL`。

服务使用 MCP `2024-11-05`、UTF-8 换行分隔 JSON-RPC 2.0。默认提供 `executePlan`、`queryState`、`getSubgraph` 和 `recordReview` 工具；标准输出为协议消息，诊断写入标准错误。

独立 MCP 集成可通过 `--evolution-dir` 启用演化工具。`generateCandidate` 只接受真实观测语义并生成模型候选；`checkConsistency` 要求同一 `proposalId` 和完全相同的原始候选 document，再执行 JSON Schema、引用完整性和 HermiT 校验。发布工具不会出现在模型可见的工具列表中。网页工作流使用本轮运行目录中的真实模型提案和人工审核门禁。

## 输入、报告与状态目录

| 路径 | 内容 |
| --- | --- |
| `data/initial_graph.json` | 初始图谱 |
| `ontology/00/` | 初始本体 JSON 和 Turtle |
| `data/observations_R001.json` | 默认轨迹案例 |
| `data/texts_R001.json` | 默认文本案例 |
| `data/observations_disguised.json` | 多证据案例 |
| `data/observations_insufficient.json` | 证据不足案例 |

### 案例输出

`run_demo.py` 在输出目录产生：

- `round_<roundId>.json`：状态、语义事实、计划、执行和复核结果。
- `graph_after_<roundId>.json`：更新后的图谱快照。
- `metrics.csv`：阶段耗时及逻辑写入计数；不是数据库基准测试。
- `ontology/`：本体版本索引、JSON、Turtle 和校验报告。

网页真实运行的产物位于 `reports/hermes-stage3/<运行编号>/`，包含本轮模型提案、校验、人工决定和图谱快照。CLI 报告和网页运行属于不同入口。

### 流式输出与恢复状态

| 文件 | 内容 |
| --- | --- |
| `rounds.jsonl` | 每轮处理报告、计划、事务结果和错误 |
| `metrics.jsonl` | 阶段耗时、窗口信息、排队及提交延迟 |
| `summary.json` | 最终计数、P95、本体演化与验收结果 |
| `telemetry.json` | 网页只读状态，包括运行标识、计数、最近消息和活动窗口 |
| `backfills.jsonl` | 本体发布后的派生回补结果 |
| `dead_letters.jsonl` | 消费端坏消息和迟到诊断 |

流式状态文件位于 `--state-dir` 或 `--dataset-dir`，包括 `stream_runtime/behavior.json`、轮次准备日志、本体和计划；无数据库模式另保存 `stream_graph.json`。报告目录与恢复目录用途不同，均需按需要保留。

Windows 文件原子替换遇到访问拒绝或共享冲突时会有限重试。网页状态文件仍被占用时，保留旧快照并等待下次刷新，不中断任务；业务数据写入失败仍会抛错。状态文件中的 `telemetryWriteFailures` 记录累计失败次数。

## 延迟指标与性能验收

| 指标 | 统计含义 |
| --- | --- |
| `p95ArrivalToCommitMs` | 最近最多100000条消息首次成功提交的最近秩 P95，每条消息在汇总中只计一次 |
| `arrivalToCommitMax` | 每个窗口内消息到该次提交的最大延迟；重叠窗口会重复参与 |
| `metricsMs.endToEnd` | Harness 内部处理时间，不含完整输入等待，不应单独用于端到端验收 |
| `targetMet` | 有有效样本、P95≤10000ms、没有失败/拒绝且消息已排空；模拟模式还要求无生产丢弃 |
| `semanticDerivationComplete` | 新模式的派生回补是否已完成，与首次证据入图延迟分开统计 |

模拟模式从消息生成或到达入口计时，包括队列、窗口、排队和提交。Redis 模式从 Stream Entry 入队时间计时，包括 broker 积压；要求 Redis 服务器和消费者时钟同步。新本体发布后的派生完成另行记录。

每窗最大值与消息首次提交 P95 不是同一统计量。重叠窗口和停流尾部可能超过10秒；以完整报告计算的 P95 作为更新延迟结论。`simulate` 达标退出码为 0，未达标为 2；执行错误会输出异常。

### 真实 Redis 压测

Redis 服务已启动、依赖已安装后，可运行：

```powershell
python benchmark_redis.py --redis-url redis://127.0.0.1:6379/0 --duration 60 --rate 30 --subjects 3 --window-seconds 10 --slide-seconds 2 --lateness-seconds 1
```

每次测试会创建独立 Stream、消费组、TDB2 和报告目录，并检查产生数、接收数、broker pending 及死信。报告路径打印在终端；`--label` 可指定一个尚不存在的目录名。压测脚本不负责安装或启动 Redis。实际结论应基于目标部署环境和业务负载重新测量。

## 项目结构

```text
code0/
├── run_demo.py                 # 案例命令行入口
├── run_evolution.py            # 基于观测 DeltaSemantics 的真实模型提案 CLI
├── requirements-evolution.txt # JSON Schema校验依赖
├── run_stream.py               # 流式模拟、Redis生产与消费
├── benchmark_redis.py          # Redis至TDB2链路压测
├── requirements-stream.txt    # Redis可选依赖
├── ontology_viewer.html        # 独立本体版本视图
├── mvp/
│   ├── harness.py              # 处理流程调度
│   ├── agents.py               # 语义感知与更新规划
│   ├── ontology.py             # 本体、HermiT校验与版本管理
│   ├── evolution.py            # 模型适配、算子序列、修复循环和发布前复审
│   ├── graph.py                # 图谱计划、事务和幂等
│   ├── streaming.py            # 时间窗口、后台演化、回补和运行指标
│   ├── behavior.py             # 跨窗口低速行为段
│   ├── redis_stream.py         # Redis Streams适配器
│   ├── jena.py                 # TDB2 / Fuseki存储适配
│   ├── mcp_client.py           # MCP客户端
│   ├── mcp_server.py           # MCP stdio服务
│   ├── text.py                 # 文本提取与证据对齐
│   ├── threat.py               # 威胁评估与事件聚合
│   ├── io.py                   # 原子文件读写
│   ├── playback.py             # 案例过程回放
│   ├── query_graph.py          # 持久化图谱查询入口
│   └── web_server.py           # 演示页面和只读流式接口
├── web/                        # 双视图前端、启动脚本及手册
├── docs/                       # 操作与讲解文档
├── data/                       # 初始图谱及案例输入
├── ontology/00/                # 初始本体
├── rules/                      # 规则配置和语义表达
├── hermit/                     # HermiT桥接及构建脚本
├── jena/                       # Jena/Fuseki桥接及页面
├── tests/                      # 单元及集成测试
├── storage/                    # 持久化数据和恢复状态
└── reports/                    # CLI与流式运行报告
    ├── <报告目录>/             # 每次运行的独立报告，如 demo-01、redis-01
    ├── logs/                   # 历史构建与验证日志、验证结果 JSON
    └── screenshots/            # 页面与图谱界面截图
```

`reports/logs/` 和 `reports/screenshots/` 存放一次性验证产物，与运行报告目录分开，便于归档和清理。

## 测试与故障排查

配置 Java 后，在项目根目录运行：

```powershell
$env:JAVA = 'C:\Program Files\Java\jdk-17\bin\java.exe'
Remove-Item Env:MARITIME_DATASET_DIR -ErrorAction SilentlyContinue
Remove-Item Env:MARITIME_FUSEKI_URL -ErrorAction SilentlyContinue
python -m unittest discover -s tests -v
```

测试覆盖文本证据对齐、本体一致性、规则和计划校验、事务回滚、幂等、人工复核、时间窗口、迟到消息、跨窗口行为段、派生回补、消费排空、前端状态接口及 Windows 文件占用；另含真实 HermiT、TDB2、MCP 和 Fuseki 集成。Fuseki 测试使用临时数据目录和独立端口。缺少 Jena JAR 时相关集成项会跳过，请检查测试输出。

2026-12-07 本轮验证：全量115项测试通过（含新增9项候选演化测试），日志见 [evolution-regression-20261207.log](reports/logs/evolution-regression-20261207.log)。额外通过三个案例的 CLI 生成/批准/重启读取及单位转换验收；浏览器实测通信字段案例的 HermiT 拒绝、修复、待审和模拟专家发布流程。模型 HTTP 请求格式与校验反馈使用模拟响应测试，未配置或调用真实外部模型。

| 现象 | 检查方式 |
| --- | --- |
| Java 或 JAR 不可用 | 检查 `JAVA_HOME` / `JAVA`，重新运行相应构建脚本 |
| TDB2 目录被占用 | 检查是否有其他嵌入式或 Fuseki 进程持有该目录 |
| Fuseki 连接失败或目录不一致 | 核对地址、端口和服务端挂载目录 |
| 计划编号或证据 ID 内容冲突 | 检查消息 ID 是否复用；独立场景使用新数据目录 |
| 页面没有流式消息 | 核对 CLI 是否运行，网页 `MARITIME_STREAM_OUTPUT` 是否与 `--output-dir` 相同 |
| 网页提示状态中断 | 检查流式进程、报告更新时间和输出目录 |
| 消息已接收但暂无 P95 | 等待首个窗口成功提交 |
| 停止生成后进程仍在运行 | 正在等待窗口自然超时、事务提交或回补完成 |
| 延迟折线越过10秒但P95达标 | 两种口径不同，见“延迟指标与性能验收” |
| 页面仍显示旧数据 | 手动刷新图谱/本体或检查报告目录；改配置后重启服务 |
| 页面网络图为空 | 检查 vis-network CDN 连通性及浏览器控制台 |
| telemetry 状态写入失败 | 查看文件占用警告；持续失败时检查目录权限和磁盘状态 |
| 本体已发布但图谱更新失败 | 查看报告状态；本体版本发布和图谱事务是独立阶段 |

## 范围与限制

- 网页本体演化主链路要求真实 DeepSeek 调用；模型或校验错误会停止本轮，不会自动回退到离线候选。项目不包含模型训练。
- 光电识别结果作为文本标注输入；盘旋、折返和静止等行为模式由上游提供，不直接基于原始坐标训练或识别。
- 流式感知只处理窗口增量，但存储事务当前仍处理图谱快照及候选 RDF，尚未实现面向生产规模的局部图存储。
- 当前流式示例按船舶和窗口派生标识；多租户实体消歧、业务长期状态与区域映射需按具体部署适配。
- 消费恢复尚无完整未封窗状态检查点及跨消费者协调，不提供生产级 exactly-once 保证；一个 Stream 和数据域应使用单消费者。
- 服务面向受控本机研究环境，未提供完整鉴权、HTTP MCP、自动专家审批或外部告警投递。图谱中的告警为本地候选信息。

## 网页本体提案审核

网页只有一条本体驱动的更新路径：真实输入 → 模型提案 → HermiT 检查 → 候选版本计划暂存 → 人工决定 → 本体发布与图谱提交 → 模型反馈。审核驳回时不发布本体，也不执行依赖候选版本的写入计划。恢复操作继续处理已封存的决定，不产生新的审核或模型提案。详细步骤见 [前端网页操作指南](docs/前端网页操作指南.md)。
