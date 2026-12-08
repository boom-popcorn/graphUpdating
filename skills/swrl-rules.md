# SWRL 规则 Skill

## 规则表达

规则草稿使用 `Class(?x) ^ property(?x, ?y) -> Class(?x)` 形式。前件中的类、对象属性和数据属性必须在当前本体或同一候选的声明中存在。规则必须包含 `->`，并把业务动作留在后续人工审核或确定性规划层。

例如，低速盘旋状态规则为：

```text
FishingVessel(?v) ^ hasState(?v, ?s) ^ speed(?s, ?x) ^ swrlb:lessThan(?x, 5) -> LoiteringState(?s)
```

`swrlb:` 内置谓词可以用于数值比较。项目的 HermiT 检查验证 OWL 类层次、属性声明和输入图谱断言；规则草稿还会做谓词引用检查。不要把规则草稿的标签序列化结果表述为已经执行了业务推理。

## 演化规则

新增规则使用 `rule` 算子，给出唯一 `id` 和完整 `swrl` 文本。规则引用的谓词必须已声明，动作绑定必须引用同一候选中存在的规则。规则发布前状态为 draft，专家批准后才进入版本化本体。

## 反馈处理

`checkConsistency` 返回 `violatedConstraints` 和 `unsatisfiableClasses`。收到报告后应修正候选并重新调用 `generateCandidate`，再独立调用 `checkConsistency`。不要用反馈掩盖冲突或直接修改当前版本。
