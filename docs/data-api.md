# 商品目录、列表报价与网页接口

网页搜索一次只查询本地数据库。所有价格均是采集时搜索卡片的单件展示价。用户切换地区、账号或进入商家详情后，商家显示的价格可能发生变化。

## 数据边界

| 实体 | 身份与约束 | 用途 |
| --- | --- | --- |
| Series | 数据环境与系列标识唯一，如 live / air | 系列名称、外观图键、说明。展示 Air 和 Pro 两级入口。 |
| Variant | 数据环境与配置标识唯一 | 归属系列；尺寸、芯片、内存、存储、颜色、额外硬件细节定义精确配置。配置标识不能重新指向另一台机器。 |
| Listing | 数据环境、平台、外部商品标识及链接中明确的销售规格标识唯一 | 最近一次卡片状态。可比时持有标准配置、店铺、金额、观测时间和网页入口。跨关键词复用同一条入口。普通链接没有规格标识时采用空值；带不同明确规格标识的入口可以独立发布。 |
| Observation | 幂等键唯一；附采集批次、原始记录、证据位置、时间与判定 | 每次截取到的事实，供复查未匹配项、迟到数据和价格变化。 |

`RecognizedOffer` 保存某个实采商品最新观察中的标题、系列、价格、优惠条件和可识别的配置。它通过 Listing 和 Observation 回溯原商品链接与截图。页面按商品展示识别报价，和完全核实的报价重合时只展示一次。

Series 与 Variant 的演示和实采命名空间完全独立。网页读取 PRICE_DATA_MODE 对应的环境。采集始终写入 live；写入方不能通过传参制造演示报价。演示价格不随时间过期，种子命令可以安全重复执行；实采报价在 OFFER_TTL_HOURS 窗口内可公开。

## 目录导入

Apple 中国的出厂配置可以包含 `apple_part_number` 和对应具体配置页的 `source_url`。同一环境中的完整订货号只绑定一个配置。平台的商品 ID 或销售规格 ID 单独存储。机身型号、搜索词和部分可见的订货号均不足以识别这条映射。

运行 `python manage.py import_catalog <path>` 将下面结构导入 live。数据文件顶层为 series 数组。每个 variant 的 keywords 是供定时任务复用的精确检索词。管理函数 `pricing.services.catalog_keywords()` 只返回 live 目录去重后的词。演示种子通过单独的 `python manage.py seed_demo` 命令载入。

```json
{"series":[{"id":"air","name":"MacBook Air","color":"天蓝色","image":"air","note":"13 或 15 英寸","variants":[{"id":"air13-m4-16-256","attrs":{"size":"13 英寸","chip":"M4","memory":"16GB","storage":"256GB"},"color":"天蓝色","details":"10 核中央处理器 · 8 核图形处理器","keywords":["MacBook Air 13英寸 M4 16GB 256GB 天蓝色"]}]}]}
```

目录包在一个事务中生效。同一个标识可补充标题、说明或检索词，修改硬件身份需要使用新配置标识。导入只新增或更新显式列出的条目，保留已观察到的历史。

## 一次入库

调用 `pricing.services.ingest_observation(record, *, observed_at, evidence_path, run_id)`。时间带时区，截图文件保存在采集证据目录。原始数据及判定原因写入 Observation。接口返回 `published`、`review`、`duplicate` 或 `superseded`。

| 字段 | 约定 |
| --- | --- |
| platform / listing_id / url | jd、taobao 或 pdd；外部商品号为数字字符串；从同一张列表卡片的真实链接取得并验证平台、主机、路径与商品号。 |
| keyword / rank | 采集关键词和该卡所在位置。仅供溯源。 |
| title / shop / evidence_text | 页面标题、店名和卡片中能读到的文字。 |
| series / attrs / color / details | air、pro 等目录标识；四个基础规格和可辨识的颜色、硬件细节。未知留空。 |
| price_fen / price_text / price_kind | 整数分、价格标签原文、exact/from/conditional/unknown。保留价格旁的“起”“券后”等限定词。 |
| ambiguous / available | 多配置混标、主商品身份不清等记为 ambiguous；可售状态 true / false / null。明确无货时撤销当前报价。 |

只有依据卡片可确定单个目录配置、店铺和明确单件价格，且金额可由原价格标签核对时，记录才进入同配置最低价比较。条件价、区间价、多选项、缺关键字段、与目录冲突、异常或越界链接均进入 review。系列、展示价与商品入口有原始证据的卡片仍可单独展示为识别报价。目录之外的属性组合不得按最相近的配置补全。一次更晚的含糊卡片使同一商品的旧价格退出同配置比价。迟到旧任务保留历史，不覆盖更新的状态。采集失败且没有取得卡片时，现有值按自身 TTL 到期。价格和目标变化时，报价版本递增。

跨店最低价只比较同一个 Variant。按当前平台和店名归店，同一家店有多个匹配入口时只返回价格最低的一条，价格相同按稳定的 ID 排序。价格观察时的普通商品网页入口可能打开商家的默认规格。网页应提示买家核对商家实际展示的配置。

## HTTP 接口

同源 JSON GET 接口均以 UTF-8 返回，未知资源 404、无效参数 400。price_fen 为人民币整数分。mode 为 demo / live。网页使用最后选中的 variant.id 校验响应，避免慢请求覆盖新配置。

| 路径 | 成功响应 |
| --- | --- |
| /api/series?q=MacBook | `{items:[{id,name,color,image,note}],mode}`；查询不命中时 items 为空。|
| /api/series/air/variants?q=MacBook | `{series,items:[{id,attrs,details,color}],mode}`；返回该系列实际存在且匹配查询的配置。 |
| /api/variants/air13-m4-16-256/offers | `{variant,items:[{id,shop,platform,price_fen,observed_at,version}],recognized_items,mode}`，两组报价各自按价格升序。两组均为空时返回 `empty_scope`，值为 `catalog` 表示当前模式全站无报价，`variant` 表示其他配置或系列有报价。如果其他系列有识别报价，还会返回 `suggested_series`。 |
| /api/offers/42/destination?version=3 | `{kind,url,offer,variant,series}`。external 的 url 为校验过的平台商品 HTTPS 地址；demo 的 url 为 null，网页在本地展示示例商品。 |

系列列表包含 `recognized_count`。系列配置接口和配置报价接口都返回 `recognized_items`，其中的 `id` 是商品记录 ID，`version` 是截图观测 ID。配置不兼容的识别价仅在系列下可见。前端使用 `GET /api/recognized-offers/<id>/destination?version=<version>` 获取该条商品的原始平台入口。确认时校验商品 ID、销售规格、时效和观测版本。

购买入口校验原报价 ID 和版本。若报价失效、过期、转入复核等，返回 410；当前有效报价已改价或变更店铺、配置、购买入口时返回 409。网页保留原配置，重新获取报价，由用户决定后续购买。

## 数据验收

- 相同商品被两个关键词找到后，最低价列表中仍只有该店一条。
- 重播相同观测保持幂等；旧观测延迟到达不会覆盖新版报价。
- 列表上存在“起”“券后”或多个存储配置时，最低价列表中排除这条记录。
- 256GB 与 512GB 两个指纹独立排序，选择不同容量可以更换获胜店铺。
- 过期的报价及旧的购买目标均不能产生跳转。演示记录在实采模式下不可见。
- 采集来源、字段及时间可回溯至记录的证据路径，原始截图和个人浏览器状态保存在本地私有目录。

相同精确硬件身份由发现任务提出新标识时，保留原配置 ID 并合并关键词。管理后台以只读方式展示系列、配置、店铺条目与历史观测，目录变更经受校验的导入流程执行。
