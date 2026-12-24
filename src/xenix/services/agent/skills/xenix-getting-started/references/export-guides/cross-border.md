核对日期：2026-12；平台界面常改版，路径以「一般在」表述，找不到时请用户在后台搜索「导出」或「报表」。

## Amazon Seller Central（亚马逊）

- **适合回答**：ASIN/SKU 销量与销售额排行、流量与转化（Sessions、Unit Session Percentage）、Buy Box 占比、FBA 备货与断货风险、退货率、FBA 与自发货渠道对比、利润核算（需结合付款报表）。
- **导出什么**：分三类，按问题选：
  - **Business Reports（业务报告）**：By Date 下的 `Sales and Traffic`（按日/周/月汇总），By ASIN 下的 `Detail Page Sales and Traffic by Child Item`（一行一个子 ASIN，所选时间段汇总）。适合看商品排行和转化率，但它是汇总报表，没有订单号，做不了「一单里买了哪些商品」的组合分析或复购分析。
  - **订单报表**：`All Orders` 报表（含 FBA 和自发货，一行一个订单商品行，带 amazon-order-id、sku、asin、quantity、item-price、purchase-date 等），组合、复购、时段分析用它。另有自发货专用的 Order Reports（Orders > Order Reports），只含卖家自配送订单。
  - **FBA 库存**：`Inventory Ledger`（库存分类账，可看期初/期末、入库、售出、退货、调整）和 Manage FBA Inventory 类报表（含 `afn-fulfillable-quantity` 可售数量）。备货分析用这两张。
  - 结算/利润：Payments > Reports Repository 或 Date Range Reports 的 `Transaction` 报表（含佣金、FBA 费、退款、广告费扣款）。
- **一般在哪里导出**：PC 端 Seller Central 顶部菜单 `Reports`：
  - `Reports > Business Reports`，左侧选报表，设 From/To 日期，右上角 `Download (.csv)`。
  - `Reports > Fulfillment`，左侧 Sales 下找 `All Orders`，Inventory 下找 `Inventory Ledger` 及其他库存报表；选时间后 `Request .txt/.csv Download`，生成后在同页下载。
  - `Reports > Payments > Date Range Reports`，Generate Report 选 Transaction。
  - 需要主账号，或子账号（User Permissions）被授予对应报表的 View/Edit 权限。Amazon Seller App（手机端）可看部分业务数据，导出报表未核实，建议用 PC 端。
- **格式与限制**：Business Reports 为 CSV，第三方资料称可回看约 2 年（官方页面未直接写明，未核实）。All Orders 为 tab 分隔 txt（部分站点也提供 csv），异步生成后下载；单次时间跨度上限各资料说法不一（30 天、自定义区间均有人提到），未核实，建议按月分批。自发货 Order Reports 文件保留 30 天，且不支持生成 30 天以前的此类报表。Payments 报表第三方称每份最长约 6 个月区间（未核实）。
- **常见坑**：
  - 时区：后台与 All Orders 的 purchase-date 一般按美国太平洋时间（PST/PDT）显示/计算，API 原始数据是 UTC；与本地日报对不上时先查时区。欧洲、日本站的时区口径未核实。
  - Business Reports 的 `Ordered Product Sales` 是下单金额，未扣退款、佣金、FBA 费，不等于利润；利润需结合 Transaction/Settlement 报表。
  - All Orders 一行一个商品行，一单多商品会有多行；统计单量要按 amazon-order-id 去重。取消单（order-status = Cancelled）要剔除，Pending 单金额可能为空。
  - 多站点（美/欧/日）、多店铺需分别切换站点导出，币种不同，合并前要换算。
  - 买家姓名、地址多数已脱敏或不提供，不能做基于手机号/邮箱的复购识别；复购一般不可直接做，可用 buyer-email 匿名字段（若有）近似，未核实。
  - 2023 年起多张旧库存报表被 Inventory Ledger 取代，老教程里的报表名可能找不到。

## TikTok Shop

- **适合回答**：商品/SKU 销量排行、组合购买、达人/直播/短视频带货渠道对比、优惠力度对实收的影响、退款率、结算对账。
- **导出什么**：订单导出（Orders Report，一般一行一个 SKU 商品行，含订单号、SKU、数量、商品小计、卖家优惠、平台优惠、运费、支付时间等）；Data Compass（数据罗盘/Business Compass）里的商品分析导出（汇总表，只能看排行）；财务结算报表（Statements/Payouts，按结算日期）；联盟 Affiliate 数据单独导出。
- **一般在哪里导出**：PC 端 Seller Center，一般在 `Orders > Manage Orders`（订单 > 订单管理），按状态和日期筛选后点 `Export`（导出订单），选择范围和格式，生成后在 `Export History`（导出记录）下载。财务一般在 `Finance > Statements`；数据罗盘一般在 `Data Compass > Product Analytics`。不同站点/跨境店与本土店菜单可能不同。App 端导出未核实。子账号需要订单/财务权限。
- **格式与限制**：CSV 或 Excel 可选（据第三方教程）；单次时间跨度上限未核实；财务报表第三方称单次最长 90 天、为多 sheet 的 Excel（未核实）。异步生成，到导出记录下载。
- **常见坑**：
  - 订单导出不含平台佣金、手续费和最终结算金额，这些在财务报表里，且财务报表按结算日期而非下单日期，两张表时间口径不同。
  - 卖家优惠与平台补贴分列，算实收时要区分；退款/取消订单需按状态剔除。
  - 跨境店多站点（美、英、东南亚）需分别导出，时区与币种按站点。
  - 买家信息一般脱敏，复购识别能力有限（未核实具体字段）。

## Temu 卖家中心

- **适合回答**：SKU 销量与备货（全托管）、核价与供货价对比、退货/售后率、半托管订单的组合与履约。
- **导出什么**：取决于模式：
  - **全托管**：卖家看到的主要是 SKU 维度的销售数据（销量、供货价、备货单/发货单），没有面向消费者的订单明细；一般只能做商品排行和备货分析，做不了顾客复购和一单组合。
  - **半托管/本土店（卖家自发货）**：订单管理里可「导出订单」，得到订单商品明细；财务里有结算明细（按订单查看）可下载。
- **一般在哪里导出**：PC 端卖家中心（全托管与半托管/本土店入口不同）。销售数据一般在「数据中心」或「销售管理」类模块；半托管订单一般在「订单管理」筛选「待发货」等状态后点「导出订单」；结算一般在「财务 > 付款 > 所有结算」按订单查看后下载（本土店资料）。具体菜单名第三方说法不一，均未核实。App 端导出未核实。
- **格式与限制**：Excel（xlsx）为主，CSV 未核实；单次时间跨度、行数上限、保留期均未核实。
- **常见坑**：
  - 全托管的「销售额」通常是按供货价计的卖家收入口径，不是消费者实付金额，不能和其他平台的 GMV 直接比较。
  - 每日销量据称次日凌晨统计归零，退款、退货会事后调整销量。
  - 订单不能拆分；导出的订单表与结算表口径（下单日 vs 结算日）不同。
  - 第三方资料多为 2024 年左右，界面改动频繁，以后台实际为准。

## Shopee（虾皮）

- **适合回答**：商品/规格（variation）销量排行、组合购买、优惠券与平台补贴的影响、多站点对比、退货率、进账对账。
- **导出什么**：订单导出（`My Orders` 导出的订单报表，一般一行一个商品规格，同一订单的订单级字段在多行重复）；`My Income`（我的进账）里的进账报表/交易明细（含佣金、手续费）；`Business Insights`（商业分析）里的流量、商品等汇总数据（CSV）。
- **一般在哪里导出**：PC 端 Seller Centre，一般在「我的订单 My Orders」选订单状态（一般选全部）和日期范围，点「导出 Export」，在导出记录（报表列表）中下载；进账一般在「我的进账 My Income」页面下方的「进账报表」；商业分析一般在 `Data > Business Insights`。App 端据第三方称只有概览数据，完整报表需 PC 端。主账号或有订单权限的子账号。
- **格式与限制**：订单报表一般为 Excel；单次可选日期跨度有限（第三方称可能为 1 个月至数月，未核实），全年数据需按月或按季度分批导出再合并。保留期未核实。
- **常见坑**：
  - 一行一个商品规格，订单总额、运费、优惠券在每行重复，直接求和会重复计算；单量按订单号去重。
  - 原价、折后价、买家实付、卖家优惠与 Shopee 补贴分列，平台佣金与手续费不在订单表，在进账报表里。
  - 每个站点（新加坡、马来西亚、台湾、泰国等）单独导出，币种和时区按站点；合并前先统一币种。
  - 2026 年 1 月起 Shopee 调整了「销售额」口径（据第三方），前后数据不可直接比较。
  - 取消、未付款订单要剔除；买家信息可能脱敏。

## AliExpress 速卖通

- **适合回答**：商品销量排行、国家/地区分布、组合购买、物流与纠纷分析、流量转化（数据纵横/生意参谋）。
- **导出什么**：订单管理里的订单导出（订单明细，字段可选）；数据纵横（原「生意参谋」）的商品分析、店铺分析等汇总数据可下载；资金/结算明细另有入口（未核实）。
- **一般在哪里导出**：PC 端卖家后台，一般在「订单管理」订单列表筛选或勾选订单后点「导出」（第三方资料还提到「导出发货单」可选字段导出 Excel）；数据一般在「数据纵横 > 商品分析」，可自定义指标后下载。具体按钮名称与位置均未核实。App 端导出未核实。
- **格式与限制**：Excel 为主（未核实）；时间跨度、行数上限、保留期未核实。
- **常见坑**：
  - 官方中文帮助文档难以检索，网上教程说法互相矛盾，务必以后台实际为准。
  - 速卖通近年有全托管、半托管、自运营多种模式，全托管类似 Temu，卖家只看到 SKU 维度销售，无消费者订单明细（未核实）。
  - 多币种、多国家订单，金额口径（含/不含运费、平台补贴）需核对。
  - 网上的「AliExpress Order Exporter」等 Chrome 插件多数是买家侧导出，不适用于卖家。

## Shopify（独立站）

- **适合回答**：商品组合（一单多商品）、复购与客户生命周期、折扣码效果、渠道/地区对比、退款率、库存。
- **导出什么**：
  - **订单 CSV（Export orders）**：一单多商品时每个商品占一行（line item），后续行的订单级字段留空；含 Name（订单号）、Email、Financial Status、Paid at、Lineitem name/sku/quantity/price/discount、Subtotal、Shipping、Taxes、Total、Discount Code、Discount Amount、Refunded Amount 等。组合和复购分析用这张。
  - **交易历史（Export transaction histories）**：只含已捕获的付款记录。
  - **商品 CSV**（Products > Export）、**客户 CSV**（Customers > Export）。
  - **Analytics > Reports**：汇总报表可导出 CSV，适合看趋势，不适合组合分析。
- **一般在哪里导出**：PC 端 Shopify admin，`Orders` 页面先筛选，点 `Export`，选「当前页 / 全部 / 所选 / 按日期」，格式为 CSV，点 `Export orders`。报表在 `Analytics > Reports` 打开报表后 `Export`。需要店主或有订单/报表导出权限的员工账号。Shopify App 端报表多为打印/PDF，CSV 导出建议用 PC 端。
- **格式与限制**：只支持 UTF-8 CSV。≤50 单（或当前页）直接下载；超过 50 单或按日期导出会发邮件给操作者和店主，邮件内下载。导出耗时与量有关（官方举例 10 万行内约 1 小时内）。时间跨度和行数上限官方未写明。
- **常见坑**：
  - 一单多行：Subtotal、Total、Discount Amount、Refunded Amount 等订单级金额只在首行，按行求和会出错；单量按 Name 去重。
  - Discount Code 列只显示折扣码和草稿订单手工折扣，不含自动折扣；Lineitem discount 不含订单级折扣。
  - 部分退款在 CSV 里难以按 SKU 精确分摊，需按需用 API 或导出应用。
  - 订单导出未标时区，一般为店铺设置时区；交易历史的 Created At 带 UTC 偏移。
  - 多币种（Shopify Markets）时金额可能为结算币种或顾客币种，需核对。

## Lazada（来赞达）

- **适合回答**：商品销量排行、组合购买、站点对比、退货率、平台费用对账。
- **导出什么**：订单导出（一般一行一个商品件，常无数量列，数行即件数）；`Finance` 里的账单/交易明细（佣金、手续费）；`Business Advisor`（生意参谋）里的汇总指标 CSV。
- **一般在哪里导出**：PC 端 Seller Center，一般在 `Orders > Manage Orders`（订单 > 订单管理）按日期/状态筛选后 `Export`，选择全部或当前筛选结果下载；财务一般在 `Finance` > Account Statements / Transaction Overview；生意参谋一般在 `Data Insight > Business Advisor > Dashboard`，Key Metrics 下载 CSV。App 端导出未核实。
- **格式与限制**：Excel 或 CSV；单次日期跨度有限（具体上限未核实），全年需分月或分季导出；新版结算周期据称已从每周改为每日。
- **常见坑**：
  - 一行一个商品件，同一订单多件会多行，订单数要按订单号去重。
  - 2026 年 1 月 12 日起（据第三方转述 Lazada 公告），导出文件里买家姓名、地址、电话被脱敏；卖家自配送（DBS）有效订单例外。复购识别受限。
  - 佣金、手续费不在订单表，在财务对账单。
  - 各国站点分别导出，币种不同；大量频繁导出或使用 Cookie 类插件可能触发风控。

## eBay

- **适合回答**：商品销量、组合购买（同一买家多件）、复购（有买家用户名）、国家/地区分布、刊登表现。
- **导出什么**：Seller Hub 的 Orders 报表（订单明细 CSV，含 Manage orders 页面所见字段及 eBay 代收代缴税字段），Listings 报表（在线刊登）；Performance 下的销售报表为汇总。
- **一般在哪里导出**：PC 端 `Seller Hub > Reports > Downloads`，点 `Download report`，Source 选 `Orders`，选报表类型（All orders、Awaiting shipment 等）和日期范围；已生成的在 `Recent downloads` 重新下载。也可在 `Seller Hub > Orders`（Manage orders）表格右上角 `Download report` 导出当前筛选结果。`Reports > Schedule` 可设每日/每周/每月定时生成。商家账号即可（企业卖家自动开通 Seller Hub；个人卖家需至少一笔成交）。App 端导出未核实。
- **格式与限制**：CSV；订单报表单次日期范围 1–90 天；更早历史需分段或通过定时报表逐步积累（官方未写明更早数据的获取方式）。
- **常见坑**：
  - 旧版 File Exchange / Selling Manager 的模板和列顺序已变，旧脚本需要调整。
  - 有社区反馈 90 天下载不完整，与订单页面对不上时分段重下。
  - 多站点（ebay.com、ebay.co.uk 等）币种不同；时区口径未核实（可能为美国太平洋时间）。

## Walmart Marketplace

- **适合回答**：商品销量与收入趋势、WFS 与自发货对比、价格与 Buy Box 竞争力、库存与目录健康。
- **导出什么**：订单管理里的订单下载（Bulk Order 文件）；`Reports` 仪表盘下的 Sales、Orders、Fulfillment、Catalog（Item report）、Pricing（Buy Box）等报表；Payments 报表；Analytics 销售洞察 CSV。
- **一般在哪里导出**：PC 端 Seller Center：订单一般在 `Order Management > Orders`，选状态后右上角 `Download`（`Export Page` 当前页 / `Export All Items`）；报表一般在 `Reports` 仪表盘（seller.walmart.com/reports），On Request Reports 申请后在 `Report Activity` 下载，可设定时生成；商品报表也可从 Catalog 页 `Download View` 进入；付款在 `Reports > Payments and fees`。需要有对应模块权限的用户角色。App 端未核实。
- **格式与限制**：报表多为 CSV（订单下载格式未核实）；订单管理仪表盘只保留约 90 天订单，更早需报表或 API（API 部分为 180 天）。异步生成。
- **常见坑**：
  - 订单仪表盘 90 天限制，历史分析要尽早定期导出。
  - 订单表与付款表口径不同；WFS 费用在付款报表。
  - 时区口径未核实。

## Etsy

- **适合回答**：商品销量排行、组合购买、复购（有买家用户名）、定价与折扣、地区分布。
- **导出什么**：`Order Items` CSV（一行一个商品，含 Sale Date、Item Name、Buyer、Quantity、Price、Transaction ID、Order ID 等，组合分析用这张）和 `Orders` CSV（一行一单）；另有在售商品 Listings CSV、Etsy Payments 销售 CSV。
- **一般在哪里导出**：PC 端 `Shop Manager > Settings > Options > Download Data`，Orders 区选择类型（Orders / Order Items）和月份、年份，点 `Download CSV`。店主账号；App 端未核实。
- **格式与限制**：CSV；按月选择，全年需逐月下载；据社区反馈 Orders CSV 只包含约两周前及更早的订单（近期订单有延迟，未核实官方说明）；日期格式为美式 MM/DD/YY。
- **常见坑**：
  - 两张表要按 Order ID 关联；订单级运费、税、折扣在 Orders 表。
  - Sale Date 时区据社区称为 UTC，未核实。
  - 手续费、广告费在 Payments/账单 CSV，不在订单表。

## 领星 ERP（LingXing）

- **适合回答**：多平台、多店铺统一口径的销量、利润（订单维度利润）、库存与备货、广告与销售对照。用户已用领星时，通常优先从领星导出，省去逐个平台合并。
- **导出什么**：订单管理（多平台订单）导出、亚马逊订单/报表导出、利润报表（可到订单维度）、库存报表、销量统计（按父体/子体/MSKU/SKU/SPU/店铺）。
- **一般在哪里导出**：PC 端 Web 后台，在对应列表页（如订单管理、利润报表）点「导出」，导出任务进入「下载中心」，在下载中心查看全局导出记录并下载。订单列表支持「仅导出已选订单」和自定义导出字段（据更新日志）。亚马逊原始报告一般在「报告导出」处添加任务（选店铺、时间、报告类型），任务完成后下载，批量下载打包为压缩文件。导出受「设置 > 角色管理」的功能权限和店铺权限控制。App 端导出未核实。
- **格式与限制**：Excel 为主；单次行数上限、时间跨度、下载中心保留期未核实。下载中心「自动生成报告设置」可定时生成，但据官方文档目前只支持利润报表。亚马逊接口有配额，超出的报告任务排队到下一小时。
- **常见坑**：
  - 利润报表基于亚马逊结算数据，次日才出完整数据，近期数据会变动。
  - 子账号只能看到被授权的店铺，导出可能不全，需用主账号或确认店铺权限。
  - 领星的 MSKU/SKU 映射若未配好，按 SKU 汇总会错位。

## 店小秘

- **适合回答**：多平台（速卖通、Shopee、Lazada、TikTok、Temu 等）订单统一分析、商品组合、利润（需主账号）、包裹与物流。
- **导出什么**：订单导出，支持三种粒度：按包裹（一行一个包裹）、按订单（一行一单）、按产品（一行一个 SKU）；组合分析选「按产品」。字段通过自定义导出模板选择。
- **一般在哪里导出**：PC 端 Web 后台，先在「订单 > 订单规则 > 自定导出」新建模板（命名、勾选字段、保存）；再到订单处理列表勾选订单，点「导出订单」，选导出形式和模板。
- **格式与限制**：Excel；3000 条以下为 xlsx，超过 3000 条为 ZIP 压缩包。单次上限：官方帮助中心不同页面有「2 万条」和「20 万条」两种写法，未核实，超出需分批。订单图片导出需开通 VIP。
- **常见坑**：
  - 预估利润、成本利润率、销售利润率、税费仅主账号可导出，子账号即使有权限也只能查看。
  - 合并订单时，平台佣金、税费、优惠金额、联盟佣金只在主订单行显示，运费和退款金额主子订单分别显示；导出弹窗计数是包裹数，与订单数可能不一致。
  - 「已退款」是订单标识而非状态，需在模板里勾选「订单标识」才会导出。
  - 店小秘不实时同步平台订单，导出前先「同步订单」，否则可能漏单。
  - 库存价格需 SKU 已配对且有库存，否则为 0。

## 马帮 ERP

- **适合回答**：多平台订单统一分析、销售/采购/库存报表、备货。
- **导出什么**：订单列表导出、销售报表、库存报表、采购报表（具体报表名未核实）。
- **一般在哪里导出**：PC 端 Web 后台，一般在订单模块列表筛选或勾选后找「导出」，报表一般在数据/报表类模块。具体菜单名、自定义模板位置均未核实；官方帮助中心为 help.mabangerp.com，可让用户在帮助中心或后台搜索「导出」。
- **格式与限制**：Excel（未核实）；时间跨度、行数上限、下载中心均未核实。
- **常见坑**：
  - 马帮有通用版和亚马逊专用版，菜单不同。
  - 与其他 ERP 类似，子账号店铺权限会影响导出范围；平台佣金/结算金额与订单金额口径需核对（未核实）。

## 通用提示（跨平台）

- 组合、复购、客单价分析要「一行一个商品」级明细（订单商品行），业务报告/数据罗盘类汇总表只够做排行和趋势。
- 多平台合并前统一：订单粒度（按订单号去重）、站点与币种、时区、退款与取消口径、SKU 映射。
- 平台佣金、物流/仓储费、广告费几乎都不在订单表里，要算利润须另导结算/财务报表，且其日期多按结算日。
- 跨境平台普遍脱敏买家联系方式，复购识别能力有限，提前告知用户。

## 来源

- Amazon SP-API Order Reports：https://developer-docs.amazon.com/sp-api/docs/report-type-values-order
- Amazon SP-API FBA Inventory Reports attributes：https://developer-docs.amazon.com/sp-api/docs/fba-inventory-reports-attributes
- Amazon SP-API Analytics Reports：https://developer-docs.amazon.com/sp-api/docs/report-type-values-analytics
- Amazon Fulfillment Reports 帮助：https://sellercentral.amazon.com/gp/help/external/G201711700
- Amazon Business Reports 介绍：https://sell.amazon.com/blog/amazon-business-reports
- Amazon 时区说明（第三方）：https://docs.openbridge.com/en/articles/5053618-understanding-timezones-within-amazon-seller-central
- Amazon Business Reports 回看期（第三方）：https://help.funnel.io/en/articles/6258957-amazon-seller-central-troubleshooting
- Shopify 导出订单：https://help.shopify.com/en/manual/orders/export-orders
- Shopify 导出报表：https://help.shopify.com/en/manual/reports-and-analytics/shopify-reports/using-reports/export-reports
- Shopify 导出商品：https://help.shopify.com/manual/products/import-export/export-products
- TikTok Shop 导出（第三方）：https://blog.coupler.io/tiktok-shop-export-data/ ，https://www.echotik.live/blog/how-to-export-tiktok-shop-data/
- TikTok Shop 中文订单导出（第三方）：https://www.amz123.com/ask/EYV9hM5f
- Temu（第三方）：https://www.amz123.com/guide/pingpong/2pJDtkQr ，https://zhuanlan.zhihu.com/p/689192131 ，https://www.amz123.com/ask/CQCDJNAY
- Shopee / Lazada 订单导出与行结构（第三方）：https://www.chatexcel.co/zh/guides/analyze-shopee-lazada-orders
- Shopee Business Insights（第三方）：https://www.bigseller.com/blog/articleDetails/3631/shopee-business-insights.htm
- Shopee 台湾站订单筛选：https://seller.shopee.tw/edu/article/424
- Lazada Business Advisor（第三方）：https://anymind-group.gitbook.io/any-x/data-linkages/integrations-and-data-linkages/connection/lazada/lazada-integrating-csv-data-from-sponsored-discovery-ads-and-traffic-reports
- 速卖通（第三方问答）：https://www.amz123.com/ask/BZsgdaBM ，https://www.amz123.com/ask/EbVRjnyA
- eBay Seller Hub Reports：https://www.ebay.com/help/selling/selling-tools/sales-reports?id=4365 ，https://export.ebay.com/en/services-tools/seller-hub/seller-hub-reports/
- Walmart Reports 概览：https://marketplacelearn.walmart.com/guides/reports-overview
- Walmart 订单管理仪表盘：https://marketplacelearn.walmart.com/ca/guides/order-management-dashboard-in-seller-center
- Walmart Item report：https://marketplacelearn.walmart.com/guides/Catalog%20management/Reporting/Generate-an-item-report
- Etsy 下载数据：https://help.etsy.com/hc/en-us/articles/360035753053-How-Do-I-Download-My-Etsy-Data-
- Etsy CSV 字段（第三方）：https://www.craftybase.com/blog/how-do-i-download-a-report-of-sales-and-orders-from-etsy
- 领星下载中心：https://www.lingxing.com/help/article/downloadCenter
- 领星报告导出：https://www.lingxing.com/help/article/Reportexport
- 领星订单管理：https://www.lingxing.com/help/article/OrderMmanagement
- 店小秘自定导出：https://help.dianxiaomi.com/article/orderManagement/47 ，https://help.dianxiaomi.com/faq/orderFAQ/47
- 马帮帮助中心：https://help.mabangerp.com
