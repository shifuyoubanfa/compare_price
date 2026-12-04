# 运行与维护

## 环境与数据模式

先依 README 安装 Python 环境并迁移数据库。默认 PRICE_DATA_MODE=demo，仅呈现明确标记的示例数据。PRICE_DATA_MODE=live 切换到真实目录/报价；空库将显示无结果。后台采集始终写真实分区。SQLite 文件、采集截图、候选目录与执行报告在 var/ 下。PostgreSQL 可通过 DATABASE_URL 指定。所有设置读取进程环境，仓库提供 .env.example；可在本地复制为 .env，文件需保持私有。

## 准备目录

首次可从已知机型开始，使用仓库的初始目录；演示报价不会随标准目录导入。

```sh
python manage.py import_catalog data/starter_catalog.json
```

需要联网更新时设置 PRICE_AI_PROVIDER=bailian 和 DASHSCOPE_API_KEY。运行 `python manage.py discover_catalog --output var/discovery/catalog.json`。任务对 Apple 官方域名作有上限的搜索，目录从可核实的官方配置行整理出系列、具体配置和可复用关键词，并保存每条词的出处。文件中不包含凭据。使用 `python manage.py import_catalog var/discovery/catalog.json` 导入验过的目录。无需在每次搜索、每轮采集时重新生成目录。

百炼默认使用北京地域，文本和视觉均为 qwen3.8-flash。可在自己的运行环境通过 DASHSCOPE_REGION、DASHSCOPE_WORKSPACE_ID、DASHSCOPE_TEXT_MODEL、DASHSCOPE_VISION_MODEL 指定已开通的地域、业务空间和模型。截图识别成功与联网搜索成功分别记录。若使用智谱，可选择 PRICE_AI_PROVIDER=zhipu 并设置 ZHIPU_API_KEY。

## 采集与刷新

```sh
python -m pip install -r requirements-collector.txt
python -m playwright install chromium
python manage.py collect_prices --platform jd --keyword 'MacBook Air M4 13英寸 16GB 256GB' --limit 10
python manage.py collect_prices --limit 10
```

启用 live 模式后重新启动网页服务。一次采集支持限制平台、关键词与条数。默认读取真实目录中的去重关键词，各平台的任务独立；整个周期在网页请求之外运行。实际访问平台可能需要正常登录，可通过有界面的浏览器准备自己的持久会话。截图及结果报告保存在任务目录。有卡片但没有合格报价，与平台打不开是两种不同结果。运维时监控每个平台的成功任务数、有效卡片数、待复核比例和最近一次成功观测时间。可用系统定时任务重复启动同一命令；设置合理时间间隔并避免同时触发大量浏览器进程。

### 从已有截图回填识别报价

迁移数据库后运行 `python manage.py backfill_recognized_offers`。该命令读取已有实采观测，不访问商家或调用模型，支持重复运行。后续采集在保存观测的同一事务里维护识别报价。每条购买入口绑定当时的识别价格与来源，价格过期或被新观察覆盖后重新确认。2026 年 12 月 4 日的 24 张已归档商品卡回填得到 19 条 Air 识别报价，含 3 条京东和 16 条淘宝、天猫商品链接。

## 数据与部署

使用 `python manage.py createsuperuser` 后可从 /admin/ 访问维护后台。仅本机使用可运行 Django 开发服务器；对外部署需配置应用密钥、允许的主机、HTTPS、静态文件服务、数据库持久化与备份。Web 进程和单独调度的采集命令可共用一个应用版本。平台会话和密钥只给采集进程。数据库与引用的截图应一并备份。过期数据不参与用户最低价展示。

## 测试与故障定位

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

先以固定测试数据验证来源限制、模型结果解析、歧义处理、幂等与报价变更，再做外部验证。没有模型密钥时，演示网页及离线测试可以运行。遇到 API 认证问题、站点要求登录、空列表或页面结构变动，应检查对应任务报告与证据。跨平台返回的 HTTP 成功状态本身不能证明商品卡、规格或售价有效。

### 可复用的采集命令

只抓列表和证据时无需配置模型密钥。可以使用系统安装的 Chrome：

```sh
export PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
python manage.py collect_prices --capture-only --keyword 'MacBook Air M4 13英寸 16GB 512GB' --limit 10
```

默认采集在后台运行，遇到登录、验证或明确限流会停止该平台本批的后续查询。当前网页用户只查询数据库，搜索及选择配置均无需登录电商平台。维护人员需要手动处理平台会话时，给命令添加 `--headed --profile-dir var/profiles`。首次在弹出的本机浏览器内完成平台登录。同一平台的多条关键词共用一个浏览器会话。本批对每个平台至多等待一次人工验证，再次受限时跳过余下关键词。会话按平台分目录保存，可通过 PRICE_MANUAL_WAIT_SECONDS 调整这一次等待的时长。每次任务的 `var/runs/<任务号>/manifest.json` 有各平台结果和截图清单；配置密钥后可运行 `python manage.py collect_prices --from-run var/runs/<任务号>`。相同任务内已经成功识别的图片按服务商、模型和图像内容缓存。实采观测使用原始截图时间。任务包含失败会返回非零状态码，已完成的平台结果保留。百炼每轮目录更新发一次 turbo 联网搜索，读取命中的 Apple 官方资料并补充 Apple 对比和选购页面。搜索无来源或暂时不可用时，目录会记录原因和直接读取的官方来源。`--per-search` 和 `--max-variants` 控制上限。默认只写可检查的候选文件，`--apply` 同时导入可核对原文的候选。目录覆盖程度取决于检索返回的官方资料。

在 SQLite 本机模式直接运行即可。连接 PostgreSQL 需额外执行 `python -m pip install -r requirements-postgres.txt`。可用 `PRICE_VAR_DIR` 指定本地运行目录。切勿将登录会话、环境文件、真实截图或任务报告添加到 Git。

当资料只足够确认一些型号/规格词时，发现任务仍可生成有来源的 `search_keywords`，这些词只作搜索输入。执行下面两条命令可以让 Agent 更新目录并驱动三平台的采集：

```sh
python manage.py discover_catalog --output var/discovery/catalog.json --apply
python manage.py collect_prices --keyword-plan var/discovery/catalog.json --limit 10
```

尚未被收录为标准 SKU 的搜索结果保留观测，进入待复核。不同配置不能因为共用搜索词而合并。

目录中的 `part_number_keywords` 保存经过 Apple 官方配置核对的订货号及其来源。要测试编号能否提高某个平台的同款命中率，可使用同一份目录作为参数。这个命令在后台取图，遇到登录要求会结束该平台的任务。

```sh
python manage.py collect_prices --part-number-plan var/discovery/catalog.json --platform taobao --capture-only
```

## 2026 年 12 月 4 日实测

| 环节 | 输入与实测结果 |
| --- | --- |
| 目录 | 百炼 qwen3.8-flash 的一次 turbo 搜索返回可读取的 Apple 官方来源。结合 Apple 对比页和购买页，识别出 Neo、Air、Pro，导入 36 个有完整配置依据的 Air/Pro SKU。36 条检索词中，35 条含完整配置，另有 1 条 Neo 芯片词。 |
| 淘宝 | 一次搜索页采集取得十张真实卡，百炼识别后全部进入复核。页面将当次请求的空格显示为加号，因此这十张适合核验读图，不能据此计算严格匹配原始关键词的命中率。修复入口编码后，搜索「MacBook Air 15 英寸 M5 16GB 512GB 星光色」，核对可见输入框并截取前十张，其中九张有唯一商品 ID。百炼识别后十条全部留待复核。例如某张卡显示 7650 元，但标题同时列出 13/15 英寸、24g/32g，无法归入所搜 SKU。 |
| 京东 | 京东搜索显示“访问频繁导致无法搜索”，可见商品卡为零。另从京东官方产品频道采集四张 MacBook 卡验证读图，分别是两张起售价、一张会员条件价和一张无价格卡。四条均进入复核。此批来源单独标记为 official_channel。 |
| 拼多多 | 移动端关键词搜索要求登录，本次匿名采集返回 login_required。 |
| 购买流程 | 在隔离数据库用真实浏览器截取三张受控卡，真实调用百炼。两家同配置标价为 6199 元和 6599 元，5999 元起进入复核。真实 Django API 与浏览器页面排对最低价，两次购买确认均指向所选卡的商品地址。浏览器在本机截获测试外链，未访问模拟商品或下单。 |

真实批次的 manifest.json、report.json、截图及逐图识别缓存保存在本机 var/runs/。受控批次与数据库单独保存在 var/verification/controlled-qa/。核对浏览器流程时也覆盖了 1280×820 和 390×844 两种视口。

### 订货号与详情页核验

随后的一次百炼搜索结合 Apple 官方配置摘要生成了 36 个配置，其中 24 个具有可核对的国行订货号，涵盖 6 个 Air、10 个 Pro 和 8 个 Neo。旧目录仍保留此前核实的其他配置。后台用订货号 MDH74CH/A 搜索淘宝时遇到登录要求，未弹出交互窗口。

在独立测试库，三张受控卡只在标题写入出厂编号 MDVD4CH/A，并列明全新、店铺与价格。百炼从截图保留了编号，未给缺失的四项配置填值。程序按官方编号匹配，发布 6199 元和 6599 元，5999 元起留在复核。已从网页分别核对两条报价的购买入口。

另获准仅打开两条已采集的商品链接，未切换选项。京东的 100246087089 跳转至 pc-frequent-pro.pf.jd.com，天猫的 1028151872629 带销售规格 6203427355378 跳转至 login.taobao.com。两次都未取得商品页上选定的规格或普通售价，未新增报价。该试验只反映当时会话，没有进入结算。

用 36 条词、三个平台和前十名跑满一轮，采样上限是 1080 张卡。小规模试跑可以只选两条精确词，先比较可见卡片数、去重后商品数、可确认 SKU 数、无条件可发布报价数，并标记能否找到同配置的两家不同店铺。结果不足的样本保留截图及原因。使用 `--max-new-images 10` 一次最多识别十张未缓存的不同截图，可用 `--from-run` 接续。设置为 0 可只回放缓存。
