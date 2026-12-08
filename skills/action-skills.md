# 行动层 Skill

行动层把已经通过约束检查的语义变化交给确定性执行工具。模型只能提出声明式计划和顺序，不能执行 Python、写文件或直接修改图谱。

## 可用行动

- 创建对象：使用 `executePlan.createIndividuals`；
- 更新类型：使用 `executePlan.assertTypes`；
- 建立关系：使用 `executePlan.assertRelations`；
- 关闭旧状态：使用 `executePlan.closeStates` 并提供 `validTo`；
- 记录时间和证据：使用 `temporalValues`、`evidenceRecords`、`attachEvidence`；
- 生成事件候选：通过声明式对象和关系写入，再交给审核；
- 事实失效与补偿：用关闭状态和新的有效事实表达，失败由事务回滚处理。

所有执行计划必须有唯一 `planId` 和 `expectedSubgraph`。工具提供幂等、审计和原子回滚。行动层不能调用本体发布接口；发布由人工审核流程完成。
