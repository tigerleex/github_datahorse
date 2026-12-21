# 恒生科技指数跟踪日报（hengke-tracker）

把"恒生科技浮亏 20% 的加仓方案"变成一个每天自动跑的小项目：
**早上 9:00 拉取前一个交易日的数据 → 生成 HTML + PDF 日报 → 发邮件（附 PDF）、推微信**。

报告内容固定包含：

1. 关键指标（收盘、浮亏、成本线、MA20 偏离、ATR、RSI、量比、250 日分位、60 日箱体）
2. 威科夫结构判定（阶段、证据、关键支撑/阻力、倾向）
3. 五方圆桌（威科夫 / CIS / 李大霄 / 大摩分析师 / 高盛分析师，**框架模拟**）
4. 今天怎么做（最多 3 条，可执行）
5. 三种走势的应对（下跌 / 横盘 / 上涨，各自触发条件与动作）
6. 补仓档位表（向下四档 + 突破确认档，含触发价与资金占比）
7. 与上一份方案的对比（偏移解释）
8. 需要持续关注 + 风险控制
9. 观察标的对比（创业板指，做相对强弱参照）

> 报告是"按固定规则自动生成"的复盘材料，不构成投资建议。圆桌里的"威科夫 / CIS / 李大霄 / 大摩 / 高盛"是把这些公开方法论套用到本地数据上的**框架模拟**，不代表任何机构或个人的真实观点，也不引用其最新研报。

---

## 目录结构（MVC）

```
github_datahorse/
├─ hengke/                      # 主包
│  ├─ constants.py              # 全局常量：路径、标的、指标参数、档位、质量阈值、免责声明
│  ├─ config.py                 # 配置读取与校验（settings.json 唯一入口，字段写错直接报错）
│  ├─ models.py                 # 数据模型（M）：Instrument/Bar/IndicatorSnapshot/Plan/DailyReport…
│  ├─ utils.py                  # 基础设施：日志、原子写 JSON、带重试的 HTTP、密钥脱敏、格式化
│  ├─ services/                 # 业务逻辑：只算数，不排版
│  │  ├─ data_provider.py       # 取数：腾讯日K + 新浪快照，JSON 缓存（带 schema/复权口径）+ 限时降级
│  │  ├─ indicators.py          # SMA / ATR / RSI / 量比（剔除异常成交日）/ 分位 / 连续涨跌
│  │  ├─ wyckoff_events.py      # 威科夫事件识别：SOW/SC/AR/ST/Spring/Test/SOS/LPS + 确认日
│  │  ├─ wyckoff.py             # 把事件序列翻译成阶段、关键位、图表标注与操作含义
│  │  ├─ roundtable.py          # 五方发言 + 分歧归纳
│  │  ├─ plan.py                # 档位、情景、今日动作、关注、风险（会读圆桌结论）
│  │  ├─ diff.py                # 与上一份方案对比（快照存 data/state）
│  │  └─ quality.py             # 数据体检闸门：OK / WARN / BLOCK
│  ├─ backtest/                 # 回测：逐日 point-in-time 回放 + 绩效指标 + 基准对比
│  │  ├─ engine.py              # 档位补仓 + 结构离场，只用确认过的信号
│  │  ├─ metrics.py             # 累计/年化/最大回撤/夏普/Calmar/胜率
│  │  └─ __main__.py            # python -m hengke.backtest
│  ├─ views/                    # 展示（V）：只读模型，不计算
│  │  ├─ html_view.py           # 自包含深色网页版
│  │  ├─ pdf_view.py            # reportlab 排版的 A4 PDF（邮件附件）
│  │  ├─ wyckoff_chart.py       # 威科夫结构图（SVG + PDF 共用几何）
│  │  ├─ fonts.py               # 中文字体注册（唯一实现，返回真实可用字体名）
│  │  ├─ svg_chart.py           # 早期纯 SVG 走势图（保留，非主线）
│  │  ├─ console_view.py        # 终端摘要
│  │  └─ indicators_helper.py   # 视图层复用的轻量转发
│  ├─ delivery/                 # 投递
│  │  ├─ mailer.py              # SMTP 发信 + PDF 附件
│  │  └─ wechat.py              # Server酱 / PushPlus / 企业微信机器人
│  ├─ controllers/              # 控制（C）
│  │  ├─ report_controller.py   # 取数→体检→指标→分析→渲染 的流水线
│  │  └─ delivery_controller.py # 去重、发送、失败告警
│  └─ main.py                   # 命令行入口
├─ tests/                       # pytest：质量闸门 / 指标边界 / 配置校验 / 偏空分支 / 回测无前视
├─ config/
│  ├─ settings.example.json     # 配置模板（可提交）
│  └─ settings.json             # 你的真实配置（已在 .gitignore，不会上传）
├─ data/                        # 运行期产物（不入库）
│  ├─ cache/                    # 行情 JSON 缓存
│  ├─ state/                    # 每日快照，用于"昨天 vs 今天"对比
│  ├─ html/                     # 网页版报告（含 *_latest.html）
│  ├─ reports/                  # PDF 报告（含 *_latest.pdf）
│  └─ logs/                     # daily.log
├─ scripts/
│  ├─ run_daily.ps1             # 定时任务真正调用的入口（UTF-8 BOM，兼容中文路径）
│  └─ register_task.ps1         # 一键注册"每周一至周五 09:00"
├─ hello.py                     # 早期练手文件，保留
└─ requirements.txt
```

## 安装

```powershell
cd C:\python_learn\github_datahorse
$env:PIP_CONFIG_FILE='nul'      # 本机 pip.conf 编码异常，先绕开
python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## 配置

```powershell
Copy-Item config\settings.example.json config\settings.json
notepad config\settings.json
```

> 本机已按旧项目（`C:\python_learn\work buddy\get_BSpoint`）的凭据配好并实测通过：
> **139 邮箱** `smtp.139.com:465` + **企业微信群机器人**。发信端口会按 465 → 994 → 25 自动回退，
> 手机上开热点时 465 偶发 SSL 握手超时也能发出去。

- `portfolio.drawdown_ratio = -0.2`：当前浮亏 20%，程序据此反推成本线（`现价 / 0.8`）。
  若你已知真实成本价，把 `cost_price` 填上（如 `4553`），浮亏会按真实成本算。
- `email`：`smtp_host` 常见填法 —— QQ 邮箱 `smtp.qq.com:465`（SSL）、
  163 `smtp.163.com:465`、Gmail `smtp.gmail.com:465`。
  `password` 填**授权码**（在邮箱设置里开启 SMTP 后生成），不是登录密码。
- `wechat`：三选一
  - `channel = "wecom_webhook"`：企业微信群机器人，填 `webhook_url`（最稳）
  - `channel = "serverchan"`：填 `serverchan_key`（sct.ftqq.com 扫码即得）
  - `channel = "pushplus"`：填 `pushplus_token`（pushplus.plus）
  - `enabled = false` 时只生成报告，不推送

## 运行

```powershell
python -m hengke.main                   # 生成 + 按配置投递
python -m hengke.main --no-deliver      # 只生成，不发信
python -m hengke.main --refresh         # 忽略缓存，强制重新下载
python -m hengke.main --symbols chinext # 单独生成创业板指报告
python -m hengke.main --open            # 生成后自动打开网页版
python -m hengke.main --force-deliver   # 同一交易日已发过也再发一次
```

生成物：
- `data\html\hstech_YYYY-MM-DD.html`（网页版，双击即开）
- `data\reports\hstech_YYYY-MM-DD.pdf`（邮件附件）
- 同目录下另有 `*_latest.*` 指向最新一份

> 同一交易日默认只投递一次（`data\state\{key}_delivery.json` 记录），
> 所以法定节假日即使定时任务照常触发，也不会重复推送同一份报告。

## 回测

```powershell
python -m hengke.backtest --bars 900            # 约三年历史，含买入持有/按月定投对比
python -m hengke.backtest --bars 900 --stop-loss -0.15
```

输出 `data\backtest\{key}_backtest_YYYY-MM-DD.md`（含**规则对照表**与交易流水）与 `.json`（含 `warmup_bars`、`trade_pnls`、每笔成交份数与金额，可完整复算）。

回测的三条硬纪律：只用当日及之前的数据、只用过了 `confirm_date` 的信号、成交按收盘价+双边成本。
近期结果（2023-11 → 2026-12，770 个交易日）：

| 口径 | 累计 | 年化 | 最大回撤 | 夏普 |
|---|---:|---:|---:|---:|
| 策略（档位补仓+结构离场） | +7.7% | +2.4% | -24.5% | 0.22 |
| 买入持有（含一次买入成本） | -11.1% | -3.7% | -49.4% | 0.06 |
| 按月定投 | -1.6% | -0.5% | -49.4% | 0.14 |

> 样本只有约三年、且是"单边下跌后修复"的一段行情，**不能外推**。
> 与日报口径的逐条差异印在回测报告的"规则对照表"里，凡是简化都写在明面上。

## 测试

```powershell
python -m pytest -q          # 47 项：质量闸门、RSI/量比边界、配置校验、偏空分支、投递层、回测状态机
```

## 定时任务

```powershell
cd C:\python_learn\github_datahorse\scripts
powershell -ExecutionPolicy Bypass -File .\register_task.ps1
```

注册后每周一至周五 09:00 自动运行，日志追加到 `data\logs\daily.log`。
要求电脑开机且已登录（笔记本休眠时错过的，会在下次开机补跑）。

> **注意**：脚本不再写死个人安装路径，按 `.venv\Scripts\python.exe` → `py -3` → `python` 的顺序找解释器。
> 想彻底避免"PATH 里的 python 没装依赖"，建议在项目里建虚拟环境：
> `py -3 -m venv .venv` 然后 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。
> 脚本还带单实例锁（`data\logs\run.lock`），手动触发与定时触发撞车时第二个会直接退出。

手动验证：

```powershell
Start-ScheduledTask -TaskName HengkeDailyReport
Get-Content ..\data\logs\daily.log -Tail 30
```

## 数据源与缓存

- 日K：腾讯 `web.ifzq.gtimg.cn/.../kline`，返回字段顺序是 **开、收、高、低、量/额**（非标准 OHLC）。
- 实时快照：新浪 `hq.sinajs.cn`（必须带 `Referer: https://finance.sina.com.cn`）。
- 缓存：`data\cache\{key}_daily.json`，默认 12 小时有效（`report.cache_ttl_hours` 可改）。
  缓存里带 `schema_version` 和 `adjustment`，口径变了会自动作废旧缓存，避免"新公式读旧数据"。
- 降级上限：断网时最多用陈旧 10 天（`CACHE_MAX_STALE_DAYS`）的缓存；再旧就报错并告警，不硬着头皮出报告。
- 数据体检：新鲜度、OHLC 自洽、成交异常、单日暴涨暴跌、数据缺口。
  结论分三级——`OK` 正常出报告；`WARN` 照出但页眉标注"数据存疑"；`BLOCK` 不出建议，只留异常说明并发微信告警。
- 东方财富接口在本机不可用（连接被拒），代码里没有使用。

## 扩展新标的

只改一处：`hengke/constants.py` 的 `WATCHLIST`，加一条

```python
{
    "key": "hsi", "name": "恒生指数", "market": "hk",
    "tencent_code": "hkHSI", "sina_code": "hkHSI",
    "currency": "HKD", "role": "satellite",
}
```

然后 `python -m hengke.main --symbols hsi`。`role="satellite"` 的标的不会成为报告主体，
只会出现在"观察标的对比"里。

## 常见问题

**Q：邮件没收到？**
先看 `data\logs\daily.log` 里"邮件："那一行的返回值。常见原因：用了登录密码而非授权码、
465 端口被公司网络拦、收件箱把报告判成垃圾邮件。

**Q：报告里的圆桌是不是真实观点？**
不是。它是把五套公开方法论（威科夫量价、CIS 趋势纪律、李大霄长持低估值、大摩盈利流动性、
高盛情景概率）套到你自己的数据上跑出来的推演，用来对照不同流派的判断差异。

**Q：为什么缓存命中时代码也重新算指标？**
缓存只存原始 K 线，指标永远从原始数据重算，避免"改了公式、旧缓存还按老公式算"的隐性错误。
