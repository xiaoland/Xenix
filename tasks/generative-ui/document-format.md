# 回答文档格式（v2）

按 [OpenAI Intelligent UI](https://openai.com/index/how-we-built-intelligent-ui/) 的做法，把交互回答从「正文 + 结尾一个 xenix-ui 代码块」改为一份类 MDX 的回答文档。
v1 线程（系统提示词含 `Xenix interactive answers v1`）保持原解析，v2 线程含 `Xenix interactive answers v2`。

## 模型写什么

- 交互开启时，Agent 的最终回答就是一份文档：Markdown 段落、`<script>` 块和组件可按任意顺序穿插，数量不限。
- 组件写在块级位置：行首是 `<` 加大写字母，直到标签闭合，可跨多行。
- `<script>` 块写普通 JavaScript：useState、数据常量和辅助函数。所有 script 按出现顺序提升到组件之前执行，组件可引用其中的名字。
- Markdown 段落是静态正文；随状态变化的句子写成 `<Text>`，数字写进 Metric 等组件。
- 不含组件和 script 的回答就是普通 Markdown，按普通消息显示。
- 绑定用户本轮附上的表（不超过 25 行）：`<script data="ID">`，整张表以 rows 提供。
- 分析结果或反问之后，回答以 `<Replies>` 收尾，提供最可能的下一步；纯 Markdown 回答也可以只带一组 Replies。
- 提示词不再介绍「带入追问」（Draft），也不要求每次附带后续动作；v1 历史回答里的 Draft 仍可显示。

## 与 OpenAI 的有意差别

- 正文中不支持 `{表达式}`：历史、复制、离线、交给模型的上下文都需要不运行也能读的正文。实时句子用 `<Text>`，外观与正文一致。
- 边写边显示：模型每写约 50ms 推一次预览；已闭合的组件立即编译渲染（预览中不可操作），正在写的组件显示渐变占位，定稿后整体换成可交互版本，详见 [streaming.md](streaming.md)。

## 解析与执行

- 宿主（Python）负责切分：代码围栏内的内容不算组件；切出有序片段 markdown / jsx / script。
- 组件或 script 没有闭合时，该片段延伸到下一个空行（script 则到文末），标为 broken，后面的段落照常保留。
- 工作进程把片段拼成 `function Answer()`：script 在前，返回一个 document 节点，依次是 markdown 节点和各组件。
- 单个组件编译失败或运行时抛错，只把该处替换成一条说明，其余照常显示；script 出错时整份文档退回静态正文。
- 宿主校验逐个顶层片段进行，非法片段同样就地降级。
- 静态视图（历史未打开、交互关闭、非 Windows、复制、给模型的上下文）只含 Markdown 段落。
- 实时视图在一个面板里按顺序显示 Markdown 与组件，Markdown 用与消息气泡相同的渲染和链接处理；实时视图出现后气泡不再重复显示静态正文。
- 生成进度：流中第一次出现块级组件或 script 行即报告交互进度。
