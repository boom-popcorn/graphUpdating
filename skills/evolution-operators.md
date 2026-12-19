# 演化算子 Skill

演化算子是 MCP 工具背后的声明式能力。先调用 `listOperators` 查看当前登记的五类算子，再选择最小变更集合。

| 类型 | 适用场景 | 关键约束 | 回滚 |
| --- | --- | --- | --- |
| `data` | 新增输入字段契约 | id 唯一，datatype 受支持 | 保留原始证据和父契约 |
| `ontology` | 新增类、对象属性或数据属性 | 父类、domain、range 和单位已声明 | 保留父本体版本 |
| `rule` | 新增 SWRL 规则草稿 | 谓词已声明，必须含蕴含符 | 保留父规则集 |
| `action` | 把规则绑定到受限动作 | 规则存在，动作只能是 `recordCandidate` 或 `requestReview` | 保留父绑定 |
| `mapping` | 源字段到语义属性的映射 | datatype、单位和转换必须匹配 | 保留原字段与父映射 |

候选只允许新增，不允许覆盖既有声明。每个候选应填写 `baseOntologyVersion`、`rationale` 和 `operators`。`generateCandidate` 只产生候选并保存提案记录；`checkConsistency` 独立调用 JSON Schema 和 HermiT；两者均不会发布本体。

提案必须从本轮真实 `deltaSemantics` 推导：使用 `unknownSemantics`、`textFacts`、`modalities` 和对应证据 ID 找出当前本体无法表达的语义。新类、属性、映射和规则应能解释这批证据（例如 AIS 身份字段、视觉装备类别、轨迹行为、VHF 应答或通信特征），不得猜测输入中不存在的字段、数值或单位，也不得复用固定场景模板。名称与结构由本轮证据决定。若新增事件类，决策规划必须在候选本体上为其生成有证据来源的实例；计划、提案、校验报告与发布必须引用同一 `proposalId`。

建议流程：

1. 读取 `listOntology` 和 `listOperators`；
2. 调用 `generateCandidate`；
3. 把返回的 `proposalId` 和 `document` 交给 `checkConsistency`；
4. 若报告不一致，把 `violatedConstraints` 作为 `feedback` 再生成一次完整候选；
5. 通过后等待人工复审。
