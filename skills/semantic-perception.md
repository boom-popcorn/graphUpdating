# 语义感知 Agent Skill

语义感知 Agent 负责把 AIS、雷达和文本观测整理成 `DeltaSemantics` 候选。先用 `queryState` 获取实体当前状态，再用 `getSubgraph` 获取一跳关系和证据来源；观测中的时间、单位和证据 ID 由确定性代码归一化。

输出必须是声明式 JSON，包含 `vesselId`、`areaId`、`observations`、`modalities`、`evidence` 和候选变化。模型不得写图谱或本体文件，也不得把未经工具核对的关系当作事实。
