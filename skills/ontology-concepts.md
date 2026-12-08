# 本体概念 Skill

## 对象层

本项目用以下类表达海上时空知识：`Plat` 表示船舶或其他平台，`FishingVessel` 是船舶的细分类；`State` 表示状态快照，`LoiteringState` 和 `UnderWayState` 是状态细分类；`Event` 表示事件，`FishingEvent` 是事件细分类；`Env` 表示海事环境，`SensitiveArea` 表示敏感海域；`Instant` 表示时间瞬间；`Device`、`Image` 和 `Video` 表示观测设备及多模态证据。

新增类必须给出已经存在的父类。新增对象属性必须声明已经存在的 domain 和 range；新增数据属性必须声明 domain、datatype，并在需要时声明单位。现有图谱中的事实是证据输入，候选演化不直接改写这些事实。

## 关系层

常用对象属性包括：

- `hasState(Plat, State)`：平台拥有状态快照；
- `hasInstant(TemporalEntity, Instant)`：时态实体关联时间；
- `locatedIn(Plat, Env)`：平台位于环境或海域；
- `hasSubject(Event, Plat)`、`hasObject(Event, Env)`：事件的主体和客体；
- `hasDevice(Plat, Device)`：平台关联设备；
- `hasImage(Event, Image)`、`hasVideo(Event, Video)`：事件关联图像或视频证据；
- `isEmitterOf(Device, Event)`、`isReceiverOf(Device, Event)`：设备发射或接收事件；
- `dependsOn(State, Env)`：状态依赖环境。

关系方向、domain 和 range 必须与当前本体一致。语义映射的 target 必须指向已经声明的数据属性，源字段 datatype 必须匹配目标属性。

## 数据属性

当前常用数据属性包括 `speed`（`State`、decimal、kn）、`durationSeconds`（`State`、integer、s）、`travelDistance`（`State`、decimal、nm）、`timestamp`（`Instant`、dateTime）、`coordinate`（`Plat`、string）、`vesselType`（`Plat`、string）、`deviceNumber`（`Device`、string）和 `weather`（`Env`、string）。单位换算只能使用已登记的受限转换。

## 使用约束

先使用 `listOntology` 获取摘要，再根据对象、关系和数据属性生成候选。候选只包含声明式算子；模型不得写本体文件、执行图谱事务或绕过人工发布门禁。
