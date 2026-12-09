# 反馈闭环 Skill

行动执行完成后保留 commit、审计和审核结果。`recordReview` 的 `confirmed`、`rejected` 及原因必须作为下一轮 DeltaSemantics 的 `feedback` 字段输入本体演化 Agent。拒绝反馈触发重新生成和独立一致性校验，不能直接修改已发布版本。
