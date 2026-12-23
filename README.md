# 海上时空知识图谱自动更新系统

本目录对应创新基金立项申请书附件2第四部分「本体演化驱动知识图谱更新」的可运行原型。核心能力是：当海上观测出现既有本体无法表达的新概念、新规则时，由真实大模型起草本体演化算子，经 HermiT 一致性校验与人工审核发布新版本本体，再由多智能体协同把新事实写入知识图谱并形成演化反馈闭环。

## 一、环境与启动

| 依赖 | 用途 |
|---|---|
| Python 3.10+（本机 Anaconda 已带 `jsonschema`） | 运行编排脚本、MCP 服务与单元测试 |
| `jsonschema>=4.18,<5` | 校验模型返回的提案 JSON（`requirements-evolution.txt`） |
| JDK 17 + HermiT JAR | 调用 `hermit/target/hermit-validator.jar` 做本体一致性校验 |
| Hermes Agent 框架 + DeepSeek API Key | 位于 `%LOCALAPPDATA%\hermes`，提供 `AIAgent`、工具循环保护与多轮对话 |
| PowerShell、现代浏览器 | 执行启动脚本、打开人工审核页面 |

启动一次完整真跑（会消耗 DeepSeek token）：

```powershell
cd D:\HZAU\KG\code\code0
.\scripts\run_stage3_hermes.ps1
```

网页审核与演示（保持终端开启，访问 `http://127.0.0.1:8765`）：

```powershell
.\web\start_demo.ps1
```

审核后若发生状态写回失败但决定已封存，可用恢复模式重放，不重跑模型：

```powershell
.\scripts\run_stage3_hermes.ps1 -RunDirectory "D:\HZAU\KG\code\code0\reports\hermes-stage3\20261223-152251" -ResumeOnly
```

离线单元测试（不调用付费模型）：

```powershell
python -m unittest discover -s tests
```

## 二、项目目录与每个文件的核心作用

下面列出当前目录下全部文件，并逐一说明其核心作用。`reports/hermes-stage3/<运行编号>/` 下的文件按两次运行分别注释；`mvp/__pycache__/` 中为自动生成的字节码缓存，逐个列在末尾附录。

```text
code0/
├── README.md                                                    # 本文档：项目说明、目录逐文件注释、启动与验收边界
├── requirements-evolution.txt                                   # 演化提案 JSON Schema 校验的 Python 依赖声明（jsonschema）
│
├── scripts/                                                     # 真跑入口脚本
│   ├── run_stage3_hermes.ps1                                    # 一键入口：定位 Hermes Python 环境与 DEEPSEEK_API_KEY，调用外层 runner
│   ├── run_stage3_hermes.py                                     # Hermes 编排主脚本：驱动语义感知/本体演化/决策规划三个真实模型角色，审核前禁止写图
│   └── run_dual_lane.py                                         # 外层 runner：准备双通道、等待人工决定、执行 administer、支持 --resume-only 与反馈轮
│
├── mvp/                                                         # 核心业务源码（17 个 Python 模块）
│   ├── __init__.py                                              # 包标记与 MVP 范围说明
│   ├── agents.py                                                # 语义感知与决策规划的确定性逻辑：观测归一化、DeltaSemantics、计划构造与重规划
│   ├── business_view.py                                         # 将运行产物投影为前端业务展示格式（事件、属性更新、证据）
│   ├── dual_lane.py                                             # 双通道审核闸门：验签、规则激活、结论回灌、8 项复核、executePlan 调用、COMMITTED 与恢复
│   ├── evolution.py                                             # 本体演化服务：5 类算子目录与 JSON Schema、OpenAI 兼容模型适配、修复循环、提案审核与发布
│   ├── graph.py                                                 # 图谱执行：GraphStore 事务、MCPToolbox 原子操作/幂等摘要/故障注入回滚、ActionExecutionAgent 薄包装
│   ├── hermes_view.py                                           # 只读解析 Hermes 运行产物，供前端展示多角色轨迹
│   ├── io.py                                                    # 原子文件读写（临时文件 + 重试替换），防止写入中断损坏文件
│   ├── mcp_server.py                                            # MCP stdio 服务端：9 个标准工具 + 隐藏人工发布工具的分发与权限隔离
│   ├── ontology.py                                              # 本体模型与校验核心：版本管理、HermiT 调用、8 项计划校验、不可变发布
│   ├── rule_runtime.py                                          # SWRL 规则引擎：编译规则、变量填空绑定、产出类型/关系结论与 proof
│   ├── run_events.py                                            # 只追加执行事件日志（events.jsonl）与原子 JSON 写入
│   ├── run_jobs.py                                              # 后台任务管理：保证同时只有一个付费真跑，网页不接触模型密钥
│   ├── stage3_mcp_server.py                                     # Hermes 阶段三内存版 MCP 端点，复用 mcp_server.py 的分发逻辑
│   ├── text.py                                                  # 文本模态抽取：从 AIS 静态文本提取船名/呼号/申报渔具等字段并保留原文证据
│   ├── threat.py                                                # 威胁评估：基于有证据支持的规则做事件聚类、保守打分与威胁计划校验
│   └── web_server.py                                            # 本地 HTTP 服务：提供前端演示接口、运行事件轮询与只读指标
│
├── skills/                                                      # 注入给模型角色的 8 份 Skill 提示词与契约
│   ├── semantic-perception.md                                   # 语义感知角色说明：先查 queryState/getSubgraph，再产出 DeltaSemantics
│   ├── ontology-concepts.md                                     # 本体四层概念说明（对象/关系/规则/行动）与命名空间约定
│   ├── evolution-operators.md                                   # 五类演化算子与元规则：从语义缺口推导、最小变更集合与前置依赖
│   ├── swrl-rules.md                                            # SWRL 规则表达规范与合法谓词约束
│   ├── decision-planning.md                                     # 决策规划角色说明：最小执行顺序、planId、影响子图与回滚链契约
│   ├── action-skills.md                                         # 行动层原子操作清单（建对象/加类型/连关系/关闭状态/挂证据）与安全边界
│   ├── review-policy.md                                         # 人工复审门禁策略：候选生成→校验→PENDING_REVIEW→批准/拒绝，模型无发布权限
│   └── feedback-loop.md                                         # 反馈闭环说明：审核与 commit 结果作为下一轮 DeltaSemantics 的 feedback 输入
│
├── hermit/                                                      # HermiT 本体一致性校验 Java 桥接
│   ├── build.ps1                                                # 用 JDK 17 + Maven 编译 HermiT 桥接 JAR 的脚本
│   ├── pom.xml                                                  # Maven 构建配置（HermiT / OWLAPI 依赖与打包插件）
│   ├── src/main/java/org/example/maritime/HermitValidator.java   # Java 桥接源码：加载 TTL 本体、执行 HermiT 推理、输出一致性与不可满足类结果
│   ├── target/classes/org/example/maritime/HermitValidator.class # 上述 Java 源码编译后的类字节码
│   ├── target/hermit-validator.jar                              # 运行时可执行 JAR（含依赖），由 ontology.py 通过 Java 子进程调用
│   ├── target/original-hermit-validator.jar                     # Maven 生成的原始瘦 JAR（不含第三方依赖）
│   ├── target/maven-archiver/pom.properties                     # Maven 打包元数据（groupId/artifactId/version）
│   ├── target/maven-status/maven-compiler-plugin/compile/default-compile/createdFiles.lst # Maven 编译输出文件清单
│   └── target/maven-status/maven-compiler-plugin/compile/default-compile/inputFiles.lst  # Maven 编译输入源文件清单
│
├── data/                                                        # 案例输入数据
│   ├── initial_graph.json                                       # 初始图谱快照（V-017、A-03 等节点及初始关系）
│   ├── observations_R001.json                                   # R-001 轮原始观测（AIS 轨迹、雷达、VHF、加密报文等）
│   ├── observations_disguised.json                              # 伪装渔船/间谍船扩展场景观测样例
│   ├── observations_insufficient.json                           # 证据不足场景观测样例，用于验证保守判定
│   └── texts_R001.json                                          # R-001 轮 AIS 静态文本记录（船名、呼号、申报船型与渔具等）
│
├── ontology/                                                    # 本体版本库（JSON + TTL 双格式）
│   ├── versions.json                                            # 本体版本索引（latestVersion、父版本、提案 ID、校验报告路径）
│   ├── 00/ontology.json                                         # 00 版本体 JSON：14 类、11 关系、1 条基线规则 R1
│   ├── 00/ontology.ttl                                          # 00 版本体 OWL/TTL 序列化，供 HermiT 校验
│   ├── 01/ontology.json                                         # 01 版本体 JSON：经真跑演化发布的新版本（新增类、数据属性与 SWRL 规则）
│   ├── 01/ontology.ttl                                          # 01 版本体 OWL/TTL 序列化
│   ├── 01/validation_report.json                                # 01 版 HermiT 校验报告（一致性、不可满足类、耗时）
│   ├── 02/ontology.json                                         # 02 版本体 JSON：后续演化/反馈版本
│   ├── 02/ontology.ttl                                          # 02 版本体 OWL/TTL 序列化
│   └── 02/validation_report.json                                # 02 版 HermiT 校验报告
│
├── web/                                                         # 网页演示前端（原生 HTML/CSS/JS）
│   ├── start_demo.ps1                                           # 启动本地 HTTP 服务的 PowerShell 脚本（检查 JDK 17 等环境）
│   ├── index.html                                               # 演示主页面（真跑审核、业务回放、流式观测、本体视图）
│   ├── 操作指南.html                                            # 网页闭环简明操作说明（文末旧文档链接已失效，以 docs/网页操作指南_附件2真实闭环.md 为准）
│   ├── hermes.css                                               # Hermes 真跑视图样式表
│   ├── hermes.js                                                # Hermes 真跑只读展示逻辑（角色名映射、轨迹渲染，不执行模型）
│   ├── observer.js                                              # 共享执行会话轮询与状态展示（轮询不触发模型对话）
│   ├── playback.css                                             # 运行事件业务回放样式表
│   ├── playback.js                                              # 按选中运行逐帧回放事件与证据的业务逻辑
│   ├── stream.css                                               # 流式观测页面样式表
│   ├── stream.js                                                # 流式指标图表与消息窗口展示逻辑
│   ├── narrative-case.json                                      # V-017 叙事案例静态展示数据（独立示意，不代表当前运行结果）
│   ├── guide-playback.png                                       # 操作指南配图：业务回放页面
│   └── guide-stream.png                                         # 操作指南配图：流式观测页面
│
├── tests/                                                       # 离线单元测试（8 个文件）
│   ├── __init__.py                                              # 包标记，使 python -m unittest 可从项目根发现测试
│   ├── test_dual_lane.py                                        # 双通道审核、规则激活、提交与恢复机制测试
│   ├── test_hermes_dashboard.py                                 # 只读展示 API 边界回归测试
│   ├── test_mcp_evolution.py                                    # MCP 演化工具、权限隔离与提案校验测试
│   ├── test_rule_runtime.py                                     # SWRL 规则编译、变量绑定、proof 与结论测试
│   ├── test_run_observer.py                                     # 运行产物到业务视图（business_view/hermes_view）的投影测试
│   ├── test_stage3.py                                           # 阶段三角色编排、计划契约与审核门禁测试
│   └── test_text_property_updates.py                            # 文本属性更新与 ActionExecutionAgent 事务执行测试
│
├── docs/                                                        # 操作指南与开发历程记录
│   ├── 网页操作指南_附件2真实闭环.md                              # 当前代码对应的网页真跑操作指南（与附件2闭环一一对应）
│   └── 开发历程/
│       ├── plan.txt                                             # MVP 阶段的目标、范围与边界规划记录
│       ├── webPlan.txt                                          # 网页演示设计原则与分期实现计划
│       ├── 总结.txt                                             # 早期四模块（agents/ontology/graph/harness）串联总结（历史参考）
│       └── 阶段优化/
│           ├── 1 MVP收尾与工程化.txt                             # 阶段记录 1：MVP 收尾与事务/审计工程化
│           ├── 2 文本模态接入.txt                                # 阶段记录 2：AIS 静态文本模态与证据对齐接入
│           ├── 3 场景扩展-从非法渔船到伪装渔船间谍船.txt            # 阶段记录 3：伪装渔船/间谍船场景扩展
│           ├── 4 存储与执行工程化.txt                             # 阶段记录 4：图存储、事务与执行工具工程化
│           ├── 5 实时流式接入.txt                                # 阶段记录 5：实时流式窗口与延迟指标接入（历史记录）
│           ├── 6 大模型驱动的本体演化.txt                         # 阶段记录 6：引入大模型生成演化算子与审批链
│           ├── 7 多轮、多船、多海域.txt                           # 阶段记录 7：多轮演化与多主体扩展设计
│           └── 8 验证、论文与申报材料.txt                         # 阶段记录 8：真跑验证、论文与申报材料整理
│
└── reports/                                                     # 运行产物与性能验收证据
    ├── presentation-01/summary.json                             # 流式压测摘要：进程内节拍 + 内存检查点，30条/秒，P95=3.68s（达标）
    ├── redis-validation-20261125-r2/summary.json                # 流式压测摘要：Redis Streams + Jena TDB2，30条/秒，P95=4.27s（达标）
    ├── redis-validation-20261125/summary.json                   # 早期 Redis 压测失败记录：0 条接收、P95 为空（保留排查证据）
    ├── stream-check-1/summary.json                              # 流式窗口初测摘要：20条/秒、10秒窗口，P95=9.40s（达标但接近阈值）
    ├── stream-tdb-reuse-2/summary.json                          # TDB2 复用复测摘要：30条/秒，P95=2.60s（达标）
    ├── stream-tdb-reuse/summary.json                            # TDB2 复用失败记录：仅 33 条接收、0 窗口提交（保留排查证据）
    ├── stream-tdb-validation/summary.json                       # TDB2 验证失败记录：P95=66.38s、targetMet=false（保留排查证据）
    ├── stream-ui-demo/summary.json                              # 网页流式演示压测摘要：20条/秒，P95=3.20s（达标）
    │
    ├── hermes-stage3/20261222-162244/                           # 基准真跑目录（首个完整成功闭环，COMMITTED）
    │   ├── collaboration_trace.json                             # Hermes 多轮协作完整轨迹（模型消息、工具调用与结果）
    │   ├── dual_lane.lock                                        # 双通道并发互斥占位锁
    │   ├── dual_ready.json                                       # 双通道审核门禁就绪标记
    │   ├── dual_result.json                                      # 双通道最终状态（COMMITTED）与完成时间
    │   ├── events.jsonl                                          # 结构化执行事件流（阶段、耗时、校验、审核、提交）
    │   ├── events.lock                                           # 事件日志并发互斥占位锁
    │   ├── evolution_feedback.json                               # 人工决定后触发的演化反馈提案摘要与校验结果
    │   ├── graph_snapshot.json                                   # 本轮提交后的图谱快照
    │   ├── normalized_input.json                                 # 语义感知归一化输入（轨迹统计、文本事实、未知语义、模态）
    │   ├── pending_writes.json                                   # 已封存写入计划与执行状态（崩溃恢复依据）
    │   ├── plan_validation.json                                  # 8 项更新计划校验结果（全 true）
    │   ├── planning_raw_plan_1.json                              # 决策规划模型返回的原始计划 JSON
    │   ├── planning_response_1.json                              # 决策规划模型完整响应
    │   ├── process.log                                           # 启动器/外层 runner 状态与错误日志
    │   ├── review_decision.json                                  # 人工审核决定（审核人、理由、激活规则、签名）
    │   ├── review_request.json                                   # 审核请求与发起时间
    │   ├── rule_activation.json                                  # 规则激活记录与执行状态 active
    │   ├── rule_inference.json                                   # 规则命中、bindings、proof 与推出的新类型
    │   ├── run_metadata.json                                     # 运行总元数据（角色、模型、校验、发布状态）
    │   ├── run_session.json                                      # 运行会话状态汇总（含双通道状态）
    │   ├── stage3_plan.json                                      # 最终执行计划（建对象/类型/关系/属性更新/证据）
    │   ├── stage3_roles.json                                     # 各真实模型角色的完整消息与工具轨迹
    │   ├── trajectory_samples.jsonl                              # 轨迹采样原始数据
    │   ├── 本体变更审核说明_20261222-162244.html                   # 供人工审核查看的本体变更 HTML 说明
    │   ├── ontology/00/ontology.json                             # 运行私有 00 版本体 JSON 副本
    │   ├── ontology/00/ontology.ttl                              # 运行私有 00 版本体 TTL 副本
    │   ├── ontology/01/ontology.json                             # 运行私有 01 版本体 JSON（本轮演化结果）
    │   ├── ontology/01/ontology.ttl                              # 运行私有 01 版本体 TTL
    │   ├── ontology/01/validation_report.json                    # 运行私有 01 版 HermiT 校验报告
    │   ├── ontology/versions.json                                # 运行私有本体版本索引
    │   └── proposals/
    │       ├── EP-33481b9acf8242588a42ad9f9b504f70.json          # 反馈轮演化提案档案（候选本体、算子、校验结果）
    │       └── EP-e01f998fed8a4ffa9af156f9666207e4.json          # 主演化提案档案（19 项算子、HermiT 报告、人工审批记录）
    │
    └── hermes-stage3/20261223-152251/                           # 精简后最新真跑目录（审核后经 --resume-only 恢复，COMMITTED）
        ├── admin.log                                             # 管理进程启动输出日志
        ├── collaboration_trace.json                             # Hermes 多轮协作完整轨迹（含模型工具调用失败与重试过程）
        ├── dual_lane.lock                                        # 双通道并发互斥占位锁
        ├── dual_ready.json                                       # 双通道审核门禁就绪标记
        ├── dual_result.json                                      # 双通道最终状态（COMMITTED）与完成时间
        ├── events.jsonl                                          # 结构化执行事件流（含一次 WinError 5 的 run_error 与恢复记录）
        ├── events.lock                                           # 事件日志并发互斥占位锁
        ├── evolution_feedback.json                               # 人工决定后触发的演化反馈提案摘要与校验结果
        ├── graph_snapshot.json                                   # 本轮提交后的图谱快照
        ├── normalized_input.json                                 # 语义感知归一化输入（轨迹统计、文本事实、未知语义、模态）
        ├── pending_writes.json                                   # 已封存写入计划与执行状态（崩溃恢复依据）
        ├── plan_validation.json                                  # 8 项更新计划校验结果（全 true）
        ├── planning_raw_plan_1.json                              # 决策规划模型返回的原始计划 JSON
        ├── planning_response_1.json                              # 决策规划模型完整响应
        ├── process.log                                           # 外层 runner 错误日志（记录 pending_writes.json 原子替换 WinError 5）
        ├── review_decision.json                                  # 人工审核决定（激活 R2/R3，审核人 cbh，含签名）
        ├── review_request.json                                   # 审核请求与发起时间
        ├── rule_activation.json                                  # 规则激活记录（R2/R3，executionStatus=active）
        ├── rule_inference.json                                   # 规则命中（R1/R2/R3）、R3 的 bindings 与 proof
        ├── run_metadata.json                                     # 运行总元数据（全部角色使用真实模型、发布成功）
        ├── run_session.json                                      # 运行会话状态汇总（含双通道状态）
        ├── stage3_plan.json                                      # 最终执行计划（建对象/类型/关系/属性更新/证据）
        ├── stage3_roles.json                                     # 四个真实模型角色的完整消息与工具轨迹
        ├── trajectory_samples.jsonl                              # 轨迹采样原始数据
        ├── ontology/00/ontology.json                             # 运行私有 00 版本体 JSON 副本
        ├── ontology/00/ontology.ttl                              # 运行私有 00 版本体 TTL 副本
        ├── ontology/01/ontology.json                             # 运行私有 01 版本体 JSON（本轮演化结果）
        ├── ontology/01/ontology.ttl                              # 运行私有 01 版本体 TTL
        ├── ontology/01/validation_report.json                    # 运行私有 01 版 HermiT 校验报告
        ├── ontology/versions.json                                # 运行私有本体版本索引
        └── proposals/
            ├── EP-53b218c7511246338960fbe412c4bdba.json          # 反馈轮演化提案档案（候选本体、算子、校验结果）
            ├── EP-9aae67f3bb49417284ba1066accb1da3.json          # 首轮尝试生成的提案档案（后续因工具传参不一致未采用）
            └── EP-ac9b30dc56c448438a0abc2598dd2bc6.json          # 最终采纳的主演化提案（18 项算子、R2/R3、2 条行动绑定）
```

### 附录：`mvp/__pycache__/` 字节码缓存逐文件说明

以下 28 个 `.pyc` 均由 Python 运行对应 `.py` 时自动生成，仅加速导入，无需维护、可随时删除：

```text
__init__.cpython-314.pyc          # mvp/__init__.py 的 Python 3.14 字节码缓存
__init__.cpython-39.pyc           # mvp/__init__.py 的 Python 3.9 字节码缓存
agents.cpython-314.pyc            # mvp/agents.py 的 Python 3.14 字节码缓存
business_view.cpython-39.pyc      # mvp/business_view.py 的 Python 3.9 字节码缓存
dual_lane.cpython-314.pyc         # mvp/dual_lane.py 的 Python 3.14 字节码缓存
dual_lane.cpython-39.pyc          # mvp/dual_lane.py 的 Python 3.9 字节码缓存
evolution.cpython-314.pyc         # mvp/evolution.py 的 Python 3.14 字节码缓存
evolution.cpython-39.pyc          # mvp/evolution.py 的 Python 3.9 字节码缓存
graph.cpython-314.pyc             # mvp/graph.py 的 Python 3.14 字节码缓存
graph.cpython-39.pyc              # mvp/graph.py 的 Python 3.9 字节码缓存
hermes_view.cpython-39.pyc        # mvp/hermes_view.py 的 Python 3.9 字节码缓存
io.cpython-314.pyc                # mvp/io.py 的 Python 3.14 字节码缓存
io.cpython-39.pyc                 # mvp/io.py 的 Python 3.9 字节码缓存
mcp_server.cpython-314.pyc        # mvp/mcp_server.py 的 Python 3.14 字节码缓存
mcp_server.cpython-39.pyc         # mvp/mcp_server.py 的 Python 3.9 字节码缓存
ontology.cpython-314.pyc          # mvp/ontology.py 的 Python 3.14 字节码缓存
ontology.cpython-39.pyc           # mvp/ontology.py 的 Python 3.9 字节码缓存
rule_runtime.cpython-314.pyc      # mvp/rule_runtime.py 的 Python 3.14 字节码缓存
rule_runtime.cpython-39.pyc       # mvp/rule_runtime.py 的 Python 3.9 字节码缓存
run_events.cpython-314.pyc        # mvp/run_events.py 的 Python 3.14 字节码缓存
run_events.cpython-39.pyc         # mvp/run_events.py 的 Python 3.9 字节码缓存
run_jobs.cpython-39.pyc           # mvp/run_jobs.py 的 Python 3.9 字节码缓存
stage3_mcp_server.cpython-39.pyc  # mvp/stage3_mcp_server.py 的 Python 3.9 字节码缓存
text.cpython-314.pyc              # mvp/text.py 的 Python 3.14 字节码缓存
text.cpython-39.pyc               # mvp/text.py 的 Python 3.9 字节码缓存
threat.cpython-314.pyc            # mvp/threat.py 的 Python 3.14 字节码缓存
threat.cpython-39.pyc             # mvp/threat.py 的 Python 3.9 字节码缓存
web_server.cpython-39.pyc         # mvp/web_server.py 的 Python 3.9 字节码缓存
```

## 三、主链路

```text
多模态观测（轨迹 + 文本）
    ↓  语义感知（Hermes 角色 semantic_perception，MCP: queryState/getSubgraph）
归一化输入 + 语义缺口
    ↓  本体演化（Hermes 角色 ontology_evolution，MCP: listOperators/generateCandidate/checkConsistency）
候选本体 → HermiT 一致性校验 → 人工审核签字（review_decision.json）
    ↓  双通道闸门（dual_lane.py：验签、激活规则、回灌规则结论、8 项计划校验）
更新计划执行（mcp_server.py → graph.py 的 MCPToolbox：事务/幂等/回滚/审计）
    ↓  COMMITTED + 图谱快照
演化反馈轮（evolution_feedback.json）→ 下一轮输入
```

前三个智能体由 Hermes 框架驱动真实 DeepSeek 模型；行动执行刻意采用确定性代码（`dual_lane.py` + `graph.py`），不交由模型直接写图。框架图中的「Harness 编排」指这一编排机制。

## 四、验收证据与已知边界

- **本体演化闭环**：20261223-152251 运行生成 18 项演化算子（14 本体 + 2 规则 + 2 行动绑定），HermiT 校验 2.6 秒通过，人工批准激活 `R2`/`R3`，`R3` 在规则引擎真命中并带 `proof` 与 `bindings`。
- **计划与事务安全**：8 项计划校验全过；`executePlan` 采用事务、staged 副本、`planDigest` 幂等与故障注入回滚；审核后如遇 Windows 文件锁导致 `pending_writes.json` 替换失败，可用 `-ResumeOnly` 复用已封存决定安全恢复。
- **更新频率指标**：多份流式压测 `targetMet=true`，P95 到达至提交延迟 2.60–4.27 秒（另有一次初测 9.40 秒），满足附件2 ≤10 秒要求；这些摘要来自精简前的流式压测，作为历史验收证据保留。
- **边界一**：框架图左侧的视频/遥感/气象海况在真跑中未做真实解析，以 `EOAnnotation` 文本标注替代；实际使用轨迹 + 文本两种模态。
- **边界二**：`data` 与 `mapping` 两类演化算子已实现但本次未生成候选本体中的 `inputFields`/`semanticMappings`，属「已实现、未经案例验证」。
- **边界三**：候选提案中的行动绑定未落盘到发布本体，实际执行由确定性计划工具完成。
