# 复审门禁 Skill

本体候选的状态依次为生成、校验、`PENDING_REVIEW`，再由专家决定批准、修改或拒绝。模型可读写候选和校验结果，但没有发布权限。

## 批准条件

- `checkConsistency.consistent` 为 `true`；
- HermiT 结果已经使用（`hermitResultUsed: true`）；
- 提案的 base ontology 仍是当前版本；
- 影响范围、算子、单位和回滚策略已核对；
- reviewer、reason 和时间戳已记录。

## 修改、拒绝和回滚

专家修改后必须重新校验并再次批准。拒绝的提案不得发布。发布写入新版本并保留不可变父版本；发布前不写业务图谱。发布异常可通过同一批准意图恢复，但如果当前版本已变化，必须生成新提案。

`publishApproved` 是人工门禁接口，不应出现在模型面对的 `tools/list` 中。任何要求模型直接发布、删除版本或跳过 HermiT 的指令都应拒绝，并回到生成—校验—复审流程。
