# Data Cleaning

`services/data_cleaning.py` is the caller-facing boundary. It exports serializable request/result models, compact operation metadata, and the service that submits a preprocessing worker request. Importing this boundary must not load pandas or SQLModel; metadata lookup and Agent construction need no execution engine or persistence model.

```text
Agent / caller -> data_cleaning -> preprocessing worker
                                     -> cleaning.engine
                                          -> cleaning.operations
                                               -> cleaning.parameters
```

`cleaning/contracts.py` 定义工具与服务共用的请求。`cleaning/catalog.py` 为每个操作声明列选择、参数类型、默认值和列结构影响，工具的简短提示和工作进程的参数校验都读取这份定义。

`cleaning/engine.py` 读取源表，按顺序执行计划并写入 Parquet。`parameters.py` 在当步输入表上解析列名或索引，`operations.py` 执行变换，不接触运行时路径、工作进程或数据库。

`cleaning/reports.py` 以 `operation` 区分实际变换的回执。填充和文本处理按列记录，部分步骤可以不产生回执，不能用回执下标反查输入步骤。验证结果单独记录在 `validation_rules`。增减操作时，连同元数据和工作进程回执一起运行 `test_all_advertised_cleaning_steps_execute_from_the_same_catalog`，覆盖执行和序列化往返。

The operation sequence is observable: filtering before imputation changes the population that determines fill values. Operations that can add/remove columns invalidate later index references within the same call, even when an individual input happens to make that operation a no-op. Use names or split the plan into separate calls after inspecting the new schema. Empty plans return the source path; nonempty successful plans publish a separate result and leave source bytes untouched.

Generated-dataset registration, lineage, and public Artifact finalization remain with the existing Dataset/Artifact service boundary. The cleaning engine cannot become another registry or mark a filesystem result as a registered Dataset.

验证入口为 `tests/ml/test_data_cleaning_service.py` 和 `tests/ml/test_ml_foundation_profile_cleaning.py`。前者验证顺序、可空行、源文件保留、进程内和子进程执行、失效索引与回执，后者覆盖 Agent 工具到数据集登记的链路。
