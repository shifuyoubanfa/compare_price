# 运行与维护

## 环境与数据模式

先依 README 安装 Python 环境并迁移数据库。默认 PRICE_DATA_MODE=demo，仅呈现明确标记的示例数据。PRICE_DATA_MODE=live 切换到真实目录/报价；空库将显示无结果。后台采集始终写真实分区。SQLite 文件、采集截图、候选目录与执行报告在 var/ 下。PostgreSQL 可通过 DATABASE_URL 指定。所有设置读取进程环境，仓库提供 .env.example；可在本地复制为 .env，文件需保持私有。

## 准备目录

首次可从已知机型开始，使用仓库的初始目录；演示报价不会随标准目录导入。

```sh
python manage.py import_catalog data/starter_catalog.json
```

需要联网更新时设置 ZHIPU_API_KEY。运行 `python manage.py discover_catalog --output var/discovery/catalog.json`。任务对 Apple 官方域名作有上限的搜索，调用模型组织成系列、具体配置和可复用关键词，并保存来源。文件中不包含凭据。使用 `python manage.py import_catalog var/discovery/catalog.json` 导入验过的目录。无需在每次搜索、每轮采集时重新生成目录。

## 采集与刷新

```sh
python -m pip install -r requirements-collector.txt
python -m playwright install chromium
python manage.py collect_prices --platform jd --keyword 'MacBook Air M4 13英寸 16GB 256GB' --limit 10
python manage.py collect_prices --limit 10
```

启用 live 模式后重新启动网页服务。一次采集支持限制平台、关键词与条数。默认读取真实目录中的去重关键词，各平台的任务独立；整个周期在网页请求之外运行。实际访问平台可能需要正常登录，可通过有界面的浏览器准备自己的持久会话。截图及结果报告保存在任务目录。有卡片但没有合格报价，与平台打不开是两种不同结果。运维时监控每个平台的成功任务数、有效卡片数、待复核比例和最近一次成功观测时间。可用系统定时任务重复启动同一命令；设置合理时间间隔并避免同时触发大量浏览器进程。

## 数据与部署

使用 `python manage.py createsuperuser` 后可从 /admin/ 访问维护后台。仅本机使用可运行 Django 开发服务器；对外部署需配置应用密钥、允许的主机、HTTPS、静态文件服务、数据库持久化与备份。Web 进程和单独调度的采集命令可共用一个应用版本。平台会话和密钥只给采集进程。数据库与引用的截图应一并备份。过期数据不参与用户最低价展示。

## 测试与故障定位

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

先以固定测试数据验证来源限制、模型结果解析、歧义处理、幂等与报价变更，再做外部验证。没有 ZHIPU_API_KEY 时，演示网页及离线测试可以运行。遇到 API 认证问题、站点要求登录、空列表或页面结构变动，应检查对应任务报告与证据。跨平台返回的 HTTP 成功状态本身不能证明商品卡、规格或售价有效。

### 可复用的采集命令

只抓列表和证据时无需配置模型密钥。可以使用系统安装的 Chrome：

```sh
export PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
python manage.py collect_prices --capture-only --keyword 'MacBook Air M4 13英寸 16GB 512GB' --limit 10
```

如需普通登录会话，给命令添加 `--headed --profile-dir var/profiles`。首次在弹出的本机浏览器内完成平台登录，会话按平台分目录保存。每次任务的 `var/runs/<任务号>/manifest.json` 有各平台结果和截图清单；配置密钥后可运行 `python manage.py collect_prices --from-run var/runs/<任务号>`。相同任务内已经成功识别的图片按模型名和图像内容缓存。实采观测使用原始截图时间。任务包含失败会返回非零状态码，已完成的平台结果保留。目录更新默认发两次 search_std（Apple 中国、Apple 支持），再做一次模型整理；`--per-search` 和 `--max-variants` 控制上限。默认只写可检查的候选文件，`--apply` 同时导入可核对原文的候选。目录覆盖程度取决于检索返回的官方资料。

在 SQLite 本机模式直接运行即可。连接 PostgreSQL 需额外执行 `python -m pip install -r requirements-postgres.txt`。可用 `PRICE_VAR_DIR` 指定本地运行目录。切勿将登录会话、环境文件、真实截图或任务报告添加到 Git。

当资料只足够确认一些型号/规格词时，发现任务仍可生成有来源的 `search_keywords`，这些词只作搜索输入。执行下面两条命令可以让 Agent 更新目录并驱动三平台的采集：

```sh
python manage.py discover_catalog --output var/discovery/catalog.json --apply
python manage.py collect_prices --keyword-plan var/discovery/catalog.json --limit 10
```

尚未被收录为标准 SKU 的搜索结果保留观测，进入待复核。不同配置不能因为共用搜索词而合并。

## 本次本机验证

2026 年 12 月 4 日，使用本机 Chromium、无平台会话和关键词「MacBook Air M4 13英寸 16GB 512GB」访问了三个真实站内搜索入口。京东触发平台验证；淘宝桌面页面虽然返回 HTTP 200，实际可见的是登录弹窗；拼多多移动页面要求登录。本次三站真实可发布报价数均为零。报告按实际原因记录；这些状态不能推断手动登录后的结果。智谱实账号未配置，本次 GLM 请求契约和异常处理用受控 API 响应测试。

离线验证覆盖浏览器列表实际截图、图片输入、目录生成、同规格匹配、报价更新、失败恢复、API 和网页跳转。已在 1280×820 与 390×844 两种视口验证演示购买流程。首次启动不会把这些验证数据当成真实店铺报价。
