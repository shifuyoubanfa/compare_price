# 列表截图采集与视觉识别

同一条关键词分别提交到京东、淘宝、拼多多的站内搜索。每次每站默认观察排名前 10 张商品卡，排名按当前会话渲染的列表顺序计数。关键词、平台与采集时间共同描述这次采样。平台搜索次序和页面标价可能随时间、地区及账号变化。前端最低价表示已核对店铺在有效期内显示的最低列表标价。

## 搜索和取证

| 平台代码 | 搜索入口 | 商品证据 |
| --- | --- | --- |
| jd | search.jd.com/Search，keyword 参数 | 已渲染结果卡和卡上直接商品链接 |
| taobao | s.taobao.com/search，q 参数 | 淘宝或天猫结果卡和卡上直接商品链接 |
| pdd | mobile.yangkeduo.com/search_result.html，search_key 参数 | 移动网页结果卡和卡上直接商品链接 |

1. Playwright 访问搜索结果页，等待结果卡实际出现在页面上，滚动以加载后续卡片。采集器只访问搜索列表；每个外部商品入口都取自卡上的可见链接。未知的链接形态留作待核对。
2. 对整张卡片截图，保留同一排名、链接及实际可解析的平台商品 ID。采集器为每次调用分配独立的证据目录，重跑不会覆盖上一次截图。采集时间为带时区的 UTC 时间。
3. 每张截图通过百炼兼容接口的 image_url 发往 qwen3.8-flash。输入包含图片和提取要求，关键词与预期配置留在调度侧。商品图片上的文字按不可信数据读取。
4. 返回候选包含店名、标题、系列、可见规格、颜色、具体价格文本/整数分、价格类型、是否存在多个可能配置、可售状态以及能复核这些字段的可见原文。未知值留空。模型返回的 URL、排名与平台身份一律不作为采集元数据。
5. 入库模块核对规格、价格类别、店铺、入口和时间。只写“起”、券后、会员价、多配置共用价，或无法将报价唯一归到一个准确配置的条目，均保留候选状态。购买链接在列表中指向商品页；页面重新打开后是否保持具体规格，需要对购买落点另外验证。

截图时会临时隐藏同列表的其他商品卡，保持目标卡、标价及页面提示可见。实测两张淘宝卡的底部曾出现下一行商品图片，像素回归覆盖了该重叠情况。

## 接口

- `collection.browser.capture_search(platform, keyword, *, limit, evidence_dir, profile_dir=None, headed=False)` 同步返回 `CapturedCard` 列表。字段为 platform、keyword、rank、listing_id、url、screenshot_path 和 observed_at。数量少于上限时只返回实际取得的卡片。
- `collection.vision.extract_card(card, *, provider=...)` 返回数据字典。键包括 shop、title、series、attrs、color、details、price_fen、price_text、price_kind、ambiguous、available、evidence_text。attrs 内含 size、chip、memory、storage。
- `PRICE_AI_PROVIDER=bailian` 使用 `DASHSCOPE_API_KEY`。选择 `zhipu` 时使用 `ZHIPU_API_KEY` 和 GLM-4.6V-Flash。采集进程仅向所选服务商的官方 HTTPS 接口发送凭证。服务商或模型切换后分别缓存结果。额度不足、鉴权失败、模型不可用会停止本批识别，保留成功结果与可重放的图片。
- 调用方可以传入自己准备的独立 Playwright 浏览器用户目录。采集器会在该目录下按 jd、taobao、pdd 分开保存。不同平台和操作员使用独立目录，并避免同时写入同一用户目录。使用有界面浏览器和用户目录时，识别到普通登录或平台验证时会等待本人在该窗口操作（默认 90 秒，可将 PRICE_MANUAL_WAIT_SECONDS 设置为 1 至 3600 秒）；采集程序仅观察页面是否恢复结果列表，超时按原故障记录。若要使用本机已安装的 Chromium/Chrome，可将环境变量 `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` 设为其可执行文件绝对路径。登录态和截图保存在本地运行目录，不进入版本控制。

## 故障与维护

登录页、平台验证、明确的空结果以及结果结构无法识别需要分别记录。查询失败不能判定相应商品已下架或价格为 0。无结果卡片或链接时查看对应平台当前正常浏览器页面，检查入口、卡片边界、卡片内可点击链接及其真实商品 ID，然后更新 `collection/platforms.py` 和离线测试样例。模型识别失败时保留截图。选择器、登录态或平台访问条件有变动时，单个平台的成功率应独立统计。

## 验证

离线测试分别覆盖三站商品链接、卡片边界及排名、字段校验、条件价和多规格候选、临时 API 故障。可用本地 Chromium 运行受控 HTML 列表，检查每张 PNG 对应自己的卡片以及没有访问商品详情页。上线前用同一机型的 256GB 与 512GB 关键词各采三个平台，人工复核去重后的可确认记录数、错误定价/误配数和入口可用性。没有真实 API 密钥或平台登录态时，离线样例不能证明当次真实平台与模型的端到端结果。

参考资料：[百炼联网搜索](https://help.aliyun.com/zh/model-studio/web-search/) · [百炼接口地址](https://help.aliyun.com/zh/model-studio/base-url) · [Playwright 元素截图](https://playwright.dev/python/docs/screenshots)

### 本地回归

安装采集依赖及 Chromium 后运行 `python -m unittest tests.test_collection -v`。这些测试在本地控件中渲染三种站点格式，逐卡检查真实浏览器截图、商品链接和排名，并确认浏览器仍留在列表；模型输出与暂时限流使用受控响应覆盖。若浏览器回归显示 skipped，请先安装配套 Chromium，或指定本机浏览器后重跑。
