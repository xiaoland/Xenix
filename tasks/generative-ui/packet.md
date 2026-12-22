# Xenix 生成式回答

已确认以 [OpenAI Intelligent UI](https://openai.com/index/how-we-built-intelligent-ui/) 为主要参考，让 Agent 根据业务问题编排回答并编写交互逻辑，用 E2E 和 benchmark 识别较弱模型的失误。产品方向见 [PRD](../../docs/10-prd/README.md)，设计原则见 [Agent Harness 单元设计](../../docs/30-unit-tdd/README.md)。

已按[确认方案](plan.md)接通完整回答、原生操作、可编辑追问和历史重开。见[真实模型评估记录](results.md)和[运行说明](../../docs/40-deployment/runtime-state.md)。本轮按确认的五个原型补齐数值对比、表格、趋势试算、依据展开和口径确认。已接入交互生成进度，完整回答提交后才执行。

## 当前桌面验收

先按[运行说明](../../docs/40-deployment/runtime-state.md)准备回答运行环境，在工作树根目录运行以下命令。

```powershell
.venv/Scripts/python.exe -X utf8 tasks/generative-ui/native_review.py
```

右上角切换采购明细、组合推荐、预算试算、月结核对、口径确认。该窗口复用正式会话、输入框、原生渲染与隔离工作进程，加载[五个固定样本](../../tests/ui/fixtures/answers/)。不会向模型提交、保存会话或写入开发数据库。实际生成的界面由模型决定。
