# 同款比价

一个在本机浏览器运行的 MacBook 同配置比价工具。搜索系列，点选规格，网页自动列出有依据的店铺最低展示价；购买入口绑定当时选中的店铺报价。价格单位为人民币。

## 本地打开

需要 Python 3.10 或更新版本。推荐 Python 3.12。首次运行先在仓库根目录执行：

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000
```

在浏览器打开 <http://127.0.0.1:8000/>。Windows PowerShell 可用 `.venv\Scripts\Activate.ps1` 激活虚拟环境。默认演示模式包含示例店铺报价，体验完整流程无需平台登录和模型密钥。可体验 MacBook Air → 13 英寸 → M4 → 16GB，在 256GB 与 512GB 间切换，观察报价和商家一起变化。

## 工作方式

后台使用百炼 Flash 的一次基础联网搜索查找 Apple 官方资料，生成可复用的型号目录和配置关键词。采集器将每条词分别提交京东、淘宝、拼多多，默认截取列表前十张卡，并记录它们指向的商品。百炼视觉模型读出卡上可见的规格、店铺和价格。已核对的同配置普通标价参与最低价比较。能从截图认出系列、金额和商品入口的记录也会入库，网页在系列下展示识别报价，并注明起售价、会员价或补贴等条件。点击后打开原卡对应的商品页，保留链接中的销售规格。前台查询只读数据库。

## 文档

| 文档 | 内容 |
| --- | --- |
| [技术设计](docs/architecture.md) | 需求、边界、运行架构和验收 |
| [数据与 API](docs/data-api.md) | 目录、观测、店铺报价、接口与一致性 |
| [采集](docs/collection.md) | 各平台适配、截图和视觉提取 |
| [网页](docs/web.md) | 淡薄荷绿交互与异常状态 |
| [运行手册](docs/operations.md) | 目录搜索、真实数据采集、部署、测试和排障 |
| [定稿设计](docs/design/approved-flow.png) | 从选系列到购买的视觉参考 |

`config/` 是 Django 配置，`pricing/` 是数据与查询 API，`collection/` 是独立于请求的采集及管理命令，`web/` 是网页模板和静态资源，`data/` 是可复现的项目数据，`tests/` 和应用测试目录保存测试。个人凭据、数据库、浏览器会话、任务日志和截图仅留在被 Git 忽略的本地运行目录。

实采时在本地配置 `DASHSCOPE_API_KEY` 并安装采集依赖。使用 `collect_prices --capture-only` 可先检查某个站点能否显示商品卡，再对同一批截图调用模型。完整命令、会话准备与实测结果见[运行手册](docs/operations.md)。
