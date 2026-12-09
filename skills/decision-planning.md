# 决策规划 Agent Skill

决策规划 Agent 根据已校验的 DeltaSemantics 和 `listOperators` 返回的算子目录，决定最小执行顺序、前置依赖和回滚链。规划结果只能是声明式计划，必须包含唯一 `planId`、`expectedSubgraph`、`createIndividuals`、`assertTypes`、`assertRelations`、`closeStates`、`evidenceRecords` 和 `attachEvidence`。

规划 Agent 不调用发布接口。所有图谱写入都交给行动执行 Agent 的 `executePlan`，失败由事务回滚；人工审核结果通过 `recordReview` 作为下一轮演化反馈。
