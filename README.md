# vCCA 航季航班计划工具 —— 使用说明

本工具把 **CAAC 预先计划**、**FR24 实飞数据**与 **VAMSYS 现行航线**（FlightOpsDesk 的 `workspaces.db`，只读）逐条对账，输出 FlightOpsDesk 导入 CSV 和核查报告（网页 / 单文件 HTML）。设计与判定规则见 [docs/重构计划.md](docs/重构计划.md)。

本工具只面向 **Linux 网页服务器**（Ubuntu/Debian，systemd + gunicorn 1 worker × 8 threads + nginx HTTPS），部署步骤见 [deploy/DEPLOY.md](deploy/DEPLOY.md)。日常使用都在网页里完成（第 8 节）；命令行主要给运维和开发用。

## 1. 功能与判定逻辑

### 1.1 它做什么

每个航季，工具把三份数据逐条航线对账，算出 VAMSYS 应该**新增、调整、停用**哪些航线，生成 FlightOpsDesk 可直接导入的 CSV，并附带一份能逐条核对的报告。工具从不直接改 VAMSYS / FlightOpsDesk，CSV 均由人工确认后导入。

本工具适用于**任何航季**（冬春、夏秋都一样）：
- 航季起止日期取自 `season.toml`；不写时从计划文件 FD23/FD24 的众数推算（年份取航季文件夹名开头的四位数字，结束日期早于开始日期时自动跨年）。
- 下文的"本季"指航季开始日之后。
- 换季只需新建航季文件夹、上传新计划，不改代码（第 7 节）。

| 输入 | 含义 | 来源 |
|---|---|---|
| CAAC 预先计划（`.xls`） | 打算飞什么：班号、航段、时刻、星期、机型 | 民航局航季计划，每季上传 |
| FR24 实飞 | 实际飞了什么 | `fetch` 从 Flightradar24 增量抓取，存 `cache/fr24_cache.db` |
| VAMSYS 现行航线 | 航线库里现在有什么（基线，只读） | FlightOpsDesk 的 `workspaces.db`，网页上传 |

**对账原则：计划为基准，FR24 为证据，VAMSYS 为现状。** 计划内新增和只来自 FR24 的新增采用不同门槛（见 1.4）；既有航线只改有证据支持的字段，不能判断时保留原值。

```mermaid
flowchart LR
    P["CAAC 计划 .xls"] --> B
    F["FR24 实飞<br/>（fetch 抓取）"] --> B
    V["VAMSYS workspaces.db"] --> B
    B["build：逐条航线对账<br/>→ decisions.json.gz"] --> E["export：CSV / 报告"]
    E --> H["人工复核后<br/>导入 FlightOpsDesk"]
    H -. "同步 VAMSYS 后上传新库，再 build 一次：<br/>没有新 CSV = 已对平" .-> V
```

### 1.2 三个步骤

1. **`fetch` 抓取**
   - **抓取目标**：计划班号 ∪ VAMSYS 航线班号 ∪ 机队注册号。其中，注册号有两个来源：
     - 缓存里本季实飞过目标航司航班的飞机（新出现的自动加入，30 天没见到就移出）；
     - 各目标航司的 **FR24 机队页面**（新交付、还没飞过目标班号的飞机也能查到，只要还列在页面上就不移出）。
   - **分级刷新**：每个目标有新鲜度等级，只抓"到期"的，所以日常只有几十到几百个请求：

     | 等级 | 哪些目标 | 多久重抓 |
     |---|---|---|
     | P0 | 没抓过、上次失败，或上次 build 发现时段证据已过期的目标 | 马上 |
     | P1 | 上次 build 认为"不确定"的（没在飞、换承运人、近期实飞少、计划与实飞冲突、在新增/停用清单上…） | 24 小时 |
     | P2 | 其余稳定的 | 7 天 |

   - **限速、断点续抓与深扫**：全局限速（默认 2 次/秒），遇 429 自动降速退避，连续失败 8 次自动停；结果按 FR24 航班 id 累积进缓存，中断后可续抓。全机队注册号深扫默认每 7 天一次（`--deep` 手动触发）。货运航司（CAO）的注册号每次都抓。
   - **FR24 机队页面**（`https://www.flightradar24.com/data/airlines/<slug>/fleet`，slug 如 `ca-cca`、`cao`）：
     - 读取频率：默认每 7 天读一次（`[fetch] fleet_page_every_days`；`--fleet-pages` 或 `--deep` 立即读；只指定班号 / 注册号 / 看板的运行不按周期读）。
     - 请求数：每家目标航司 1 个请求；slug 未知时另加 1 个航司列表请求（查到后记在缓存里）。
     - 失败处理：页面打不开或读不懂（改版、被拦、要求登录、列表不完整）时只打一条警告，沿用上次的列表（从没读到过就只用缓存推导的注册号），下次运行重试，不影响本次抓取。

2. **`build` 计算**：按 1.3–1.5 对账，为每条航线生成一个"决定"并写入 `decisions.json.gz`；同时把每个目标的确定程度回写缓存，决定下次 `fetch` 抓谁。

3. **`export` 导出**：只读决策文件，生成 CSV、结果页数据（`report.json.gz` 等）和 `summary.json`，可对同一次计算重复导出。

### 1.3 build 内部流程

```mermaid
flowchart TD
    A["① 计划解析<br/>xls → 航段，北京时间换 UTC"] --> B["② FR24 观测统一<br/>归属承运人、去重、剔除"]
    B --> C["③ 证据状态<br/>这条航段本季在飞吗"]
    C --> D["④ 时段聚类<br/>实飞时刻归成几个时段"]
    D --> E["⑤ 计划校准<br/>时刻、星期按实飞修正"]
    E --> G["⑥ 机队<br/>机场等级 + 宽窄体"]
    G --> R["⑦ 对账决策<br/>计划 × VAMSYS × FR24"]
    R --> K["⑧ 核账与兜底检查<br/>记录警告"]
```

| 步骤 | 做什么 |
|---|---|
| ① 计划解析 | 只取四家目标航司（CCA / CAO / CCD / BJN）；呼号转班号（`CCA1234` → `CA1234`）；每行最多两段，北京时间减 8 小时得 UTC，跨日时星期顺移；只排一天的计划行（FD23 = FD24）单独标记；检测"去回程缺境外段"。 |
| ② 观测统一 | 以**呼号**为主键（CAO 很多记录只有呼号）；判断每条记录属于哪家承运人；剔除他司呼号、取消/备降、起降同场；按 FR24 航班 id 去重；机场代码换成 VAMSYS 口径（`[airports] alias`）。时间分三段：季前、本季（航季开始后）、近期（最新数据前 21 天）。 |
| ③ 证据状态 | 每个（承运人, 呼号, 起, 降）按顺序判一个状态：在飞 `active` / 只有排班 / 换了承运人 / 呼号改飞别的航段 / 季前飞过本季停了 / 365 天没飞过 / 没抓到数据。 |
| ④ 时段聚类 | 把实飞时刻（排班时刻优先）聚成若干"时段"，近期和实飞的样本权重更高；季中改过时刻的，旧时段作废。 |
| ⑤ 计划校准 | 见 1.4。 |
| ⑥ 机队 | 见 1.6。 |
| ⑦ 对账决策 | 见 1.5。 |
| ⑧ 安全检查 | 见 1.7。 |

### 1.4 时刻和星期怎么定

**基本原则：先认领已有班次，再看剩余实飞。**
- 判断是否飞过，需要可信的实际起飞；只有排班、没有可信实际起飞，不算实飞。
- 归属时段、判断偏时和建议时刻，优先用 FR24 排班起降时刻；没有排班起飞才用实际起降。一次晚点不能单独证明排班改了。
- 下文的「近期」默认指快照中最近一次可信实飞往前 21 天；负证还要求抓取来源足够新（默认不早于该截止时刻前 8 天）并覆盖待判班次。

**各类调整与新增的判定规则：**

- **按计划新增 `CREATE_PLAN`**：
  - 在最终目标时段里，选出近期在该时段飞过的星期；
  - 这些星期合计本季至少 2 次实飞、近期至少 1 次；不要求每个星期各飞 2 次。
- **计划漏列时段 `CREATE_EXTRA_SLOT` 和纯 FR24 新增 `CREATE_FR24`**：
  - 整条线至少 3 次实飞、跨至少 2 周；
  - 写入的每个星期都要在最终目标时段跨至少 2 个不同周飞过，且近期飞过；
  - 去掉不合格星期及同日冲突后重新检查门槛；没有合格星期则列为加班 / 包机，不进 04。
- **既有行加减星期**：
  - 加星期：新增的星期须跨至少 2 个不同周实飞过，且近期飞过，还要检查同日重叠。
  - 减星期：按没飞、重复或季中停飞减星期，需要 1.5 所列负证；若是某个星期改飞另一时段，接手的班次须确定生效，并覆盖原行拟删的全部日期。不能判断时保留原星期。
- **改时**：
  - 目标起降须明确，通常要有至少 2 次归属它的偏时实飞，其中近期至少 1 次。
  - 若新旧排班相近、实飞同时落在两边容差内，也可用先飞旧排班、随后连续飞新排班的记录证明改时；次数门槛不变，新排班须覆盖拟调整的每个星期。
- **推算到达**：
  - 有排班起飞但没有可信排班到达时，可用排班起飞加实际航段时长推算到达，用于区分候选或生成新时段。
  - 实飞归属既有 ID 后，只比起飞：起飞在容差内即为在飞，不因推算到达不同而改动或否定库内到达，也不因此标复核。
  - 若起飞已证实改时，可以用推算到达生成目标时段。
- **03 写整行**：
  - 已证实要改星期、起降沿用库值时，非整五分钟的旧到达在 03 中就近取到五分钟，报告也列出字段变化。例如 CAO1056（ID 14456843）减周六时，到达从 23:11 改为 23:10。
  - 仅为取整不会单独生成 03；保持或暂缓的库行不动。
- **拆班合并与单日计划**：
  - 计划中实际属于同一时段的拆分行可合并，星期取并集。
  - 只排一天的计划行，同航段有全季行时忽略；否则本季实飞至少 5 次时按在飞航线处理，星期按实飞。

**同日冲突：**
- 按绝对 UTC 起飞间隔判断，不按日历午夜切开。
- 同呼号、同航段的两班相距不超过 12 小时（含 12 小时）时，须分别有归属明确的不同实飞，且这两次实飞的起飞也相距不超过 12 小时；超过 12 小时不因同一日历日而冲突。
- 无法确定取舍时，保留库行原星期，冲突项标 `SLOT_CONFLICT` 供复核。

### 1.5 决策分类

先看时段是否已在计划或 VAMSYS 中，再按可归属的实飞和覆盖证据决定去向：

| 决策 | 什么时候 | 去向 |
|---|---|---|
| `KEEP` / `KEEP_UNPLANNED` | 既有时段有在飞证据，且无需调整；后者指计划未列的库行 | 不导出 |
| `UPDATE` | 既有行有足够证据调整时刻、星期或机队；Cost Index 沿用现值 | `03_routes_update` |
| `RETIRE_REDUNDANT` | 重复时段有目标历史负证，且能指出承接实飞的保留行 | `02_routes_retire`，复核 |
| `RETIRE_DEFERRED` | 计划仍列着但有充分未执行 / 停飞证据，或整行负结论依赖机队证明 | `02b_routes_retire_deferred`，复核 |
| `CREATE_PLAN` | 未配库行的计划时段在飞，并达到计划新增门槛 | `04_routes_create` |
| `CREATE_EXTRA_SLOT` / `CREATE_FR24` | 分别为计划漏列时段、计划和库均没有的时段，达到 FR24 新增门槛 | `04_routes_create` |
| `WATCH_PLAN` | 未配库行的计划时段证据不足；I1 也会把未通过最终门槛的新增降到这里 | 只在报告 |
| `RETIRE` | 计划外库行有目标历史负证，或有不与近期可归属实飞冲突的独立整线停飞证据 | `02_routes_retire`；季中停飞须复核 |
| `HOLD` | 既有时段不能判断，或去回程缺失段且没有实飞；保留原值 | 只在报告 |
| `CHARTER` / `POSITIONING` | 不达新增门槛的加班 / 包机，或调机 / 测试 | 只在报告 |
| `AIRPORT_ADD` | 拟建航线需要 VAMSYS 中没有的机场 | `01_airports_add` |

**看证据再决定是否停用或减星期：**
- **正证**：可归属的实际起飞。
- **负证与证明来源**：判断没飞时，逐个应飞日先查班号目标历史（`target`），不足时再查完整机队名单及各飞机历史（`fleet`）；所用来源必须新鲜并覆盖所需窗口。不同日期用到了两种证明，汇总记 `mixed`。覆盖不足或归属不明，记 `U`（不能判断）。
- **既有时段为 `unknown`**：
  - 计划内既有时段为 `unknown` 时 `HOLD`，不随计划改现值，也不按整线理由停用；
  - 计划外库行虽为 `unknown`，仍可在缺段保护之下依据独立且不冲突的整线证据停用。
- **按证明来源分流**：
  - 负星期依赖 `fleet` / `mixed` 时，保留该星期并标机队证明复核；
  - 整行负结论依赖 `fleet` / `mixed` 时进 02b，不进 02；
  - `target` 负证下的减星期仍须满足各自门槛：重复星期须有保留班次承接，未执行星期须至少 3 个有效未飞日且其他保留星期执飞率至少 75%。
- **缺证与复核**：缺证本身不自动标复核；若缺证压下了原本会写入的字段变化，报告列出差异并标复核。

**已有 End Date 的库行：**
- 不再重复出停用 CSV。
- 如果报告建议清空 End Date，会标记复核；03 没有 End Date 列，须人工确认和处理。只改 End Date 不出 03。

### 1.6 机队怎么选

1. **CAO / CCD / BJN**：固定机队（`rules/fleets.toml`）。
2. **CCA 先定宽体还是窄体**：看计划机型和 FR24 实际机型。偶尔的换机不算数，某机型至少飞 2 次且占比 ≥ 10%（`fr24_ac_min_share`）才计入。都没有信息时参考 VAMSYS 现值，再没有就按窄体并标记复核。
3. **按两端机场里较低的飞行区等级选机型池**（`rules/airport_grades.toml`）：
   - 3C：只有 AJ27；
   - 4C 窄体：10 型；两端都允许 757 时再加 B752；
   - 宽体：4D 只有 B762/B763，4E 13 型，4F 再加 B748；
   - 降级：宽体航线遇到 4D 以下机场，降为窄体并标记。
4. **机场排除与未定级处理**：再去掉机场排除的机型（高原机场、机位尺寸）；排除后为空就回退窄体池并标记复核。未定级的机场按 4C 处理并标记复核。

### 1.7 安全检查

- **先查 I1–I5**：
  - **I1**：把未达最终门槛的新增降为待观察，并撤回失去承接的减星期。
  - **I2**：检查机场。
  - **I3**：检查停用依据和 02／02b 分流。
  - **I4**：检查每条商业库行是否恰有一个去向，以及套用建议后是否还要再改。若报第二轮仍有动作，表示本轮没能一次对平；若库行去向不闭合，则只留下诊断报告，不出决策文件或 CSV。
  - **I5**：检查保持和调整的证据。
  - I2–I5 非零都是需要排查的程序问题。
- **逐条看 I6**：按 1.4 的 12 小时规则，列出可能同时生效、却缺少两班独立实飞依据的时段，包括库里原有的重复。每条警告给出双方 ID（或标明新增）、星期、UTC 时刻和日期例子；I6 不改决定。
- **查看计数**：报告保留每项的命中数和最多 50 个不同航线键；`summary.json` 和 `/api/runs` 提供六项计数。历史运行的 `guard: null` 表示当时未检查。
- **CSV 自检**：导出前检查列名、ID、时刻格式、星期拼写、机队 ID 是否存在，有问题就不写 CSV。
- **人工复核**：在结果页的「待确认」筛选和单独的 `_待复核` CSV 中处理标记项。可配置的门槛见网页「设置 → 全部生效值」和 `settings.toml` 的 `[thresholds]`。

**追查结论与导出字段：**
- 人工追查某条结论时，先按理由筛选，再打开该行的星期明细，看哪些日期飞过、改时或缺少覆盖。
- 自行读取导出数据时：理由码用 `rk`（逐项对应显示文字 `rz`），中文分类名用 `cat_zh`；完整时段证据在决策的 `slot_evidence` 和报告详情的 `sev`。字段说明见[接口文档](vcca/INTERFACES.md#slot-evidence-and-decision-consumers-c4)。

## 2. 目录布局

代码和数据分开。数据目录由唯一的环境变量 **`VCCA_HOME`** 指定（服务器上为 `/srv/vcca`，由 systemd 设置）：

```
/opt/vcca/app        代码（本仓库）            /opt/vcca/venv   Python ≥ 3.11 虚拟环境
$VCCA_HOME/          （= /srv/vcca）
  settings.toml                    全局设置（只写与默认值不同的键）
  seasons/<航季>/                  season.toml（可选，本季设置与覆盖）+ CAAC .xls + output/<运行>/
  vamsys/workspaces.db             VAMSYS 数据（网页上传，自动精简；备份 workspaces.<时间>.db 保留 5 份）
  rules/airport_grades.toml        机场飞行区等级、高原/机位排除
  rules/fleets.toml                机队分组与机型映射
  cache/fr24_cache.db              FR24 缓存（SQLite，按航班 id 累积；可随时中断续抓）
  state/                           网页账号 users.toml、会话、任务日志 jobs/、临时文件 tmp/、FR24 会话 fr24_session.json、
                                   网页填写的 FR24 账号 fr24_account.json（0600，优先于 vcca.env）
/etc/vcca/vcca.env                 FR24_USER / FR24_PASSWORD（只这两项；网页没填账号时使用；工具只检查是否存在，不打印）
```

- `VCCA_HOME` 不存在时，所有命令都会报"数据目录不存在"。没有其他路径设置。
- 航季文件夹：`seasons/` 下含 `season.toml` **或**标准 CAAC `（三字码）.xls` 的文件夹。
- `FlightRadarAPI/` 是借用的第三方库（MIT），不要修改。

## 3. 配置

配置按以下顺序逐键合并：**代码默认值**（`vcca/config.py` 的 `DEFAULTS` / `Thresholds`）→ **`settings.toml`**（全局）→ **`season.toml`**（本航季）。

| 文件 | 内容 |
|---|---|
| `settings.toml` | `[vamsys] workspace_id / collection`、`[operators]`、`[airports]`、`[export]`、`[fetch]`、`[thresholds]` |
| `seasons/<航季>/season.toml` | `[season]`：`name`、`start_date` / `end_date`（可省略，取计划 FD23/FD24 众数）、`plan_files`、`plan_groups`、`plan_tz_offset_min`；也可写上面任一节的同名键，只对本航季覆盖 |

- **已废弃的路径配置项**：`[vamsys] db_path`（固定 `$VCCA_HOME/vamsys/workspaces.db`）和 `[fetch] cache_dir`（固定 `$VCCA_HOME/cache`）不再是配置项，旧文件里有会警告并忽略。
- **网页编辑**：网页"设置"页可用表单或 TOML 编辑 `settings.toml`、`season.toml` 和两个规则文件（先校验再保存、自动备份、可恢复历史版本）；表单和"全部生效值"会标出每个键的来源（默认 / 全局 / 本航季）。
- **旧版一体式 `season.toml` 迁移**：

```powershell
python vcca_plan.py migrate-config --from 旧路径/season.toml            # 预览
python vcca_plan.py migrate-config --from 旧路径/season.toml --write    # 写入 $VCCA_HOME/settings.toml 和 seasons/<名>/season.toml
```

  等于默认值的键会省略；可用 `--name` 指定航季文件夹名、`--force` 覆盖已有文件。

## 4. 命令行

在代码目录下运行（服务器上用 `sudo -u vcca env VCCA_HOME=/srv/vcca /opt/vcca/venv/bin/python /opt/vcca/app/vcca_plan.py …`）：

```powershell
python vcca_plan.py            # 文字菜单
python vcca_plan.py status     # 配置、计划文件、VAMSYS、账号、缓存新鲜度
python vcca_plan.py fetch      # 增量抓取 FR24（按 P0/P1/P2 有效期）
python vcca_plan.py build      # 计算 → seasons/<航季>/output/<时间>/decisions.json.gz
python vcca_plan.py export     # 生成 CSV / 结果页数据 / summary.json（--html 另写 report.html）
python vcca_plan.py run        # fetch + build + export
python vcca_plan.py test       # 规则与格式测试（样本数据 tests/fixtures/home；--full：再用 $VCCA_HOME 真实数据只读验收）
python vcca_plan.py web-user set 名字 | list | delete 名字    # 网页账号
python vcca_plan.py serve      # 开发用网页服务器，只监听 127.0.0.1（默认端口 8770，--port 改）
```

常用参数：
- `--season 2026-27-1`：指定航季（默认取 `$VCCA_HOME/seasons` 下最新的航季）
- `fetch --dry-run`：只列出将抓的目标、请求数和预计耗时，不发请求
- `fetch --deep`：全机队注册号扫描（约 600 个请求；默认每 7 天自动做一次），同时重读机队页面
- `fetch --fleet-pages`：本次先重读 FR24 机队页面（默认每 7 天自动读一次）
- `fetch --flights CA1234,CA5678` / `--regs B-2091`：只抓指定班号 / 注册号
- `fetch --boards ZBAA,ZSPD` / `--search`：可选的机场看板 / 搜索索引（默认不抓）
- `export --run 2026-11-26_0613`：对某次计算重新导出（文件夹名是计算时的 UTC 时间）

## 5. 日常流程

1. **运行对账**：执行 `run`（或依次执行 `fetch` → `build` → `export`）。日常增量抓取通常几十到几百个请求。
2. **浏览核查报告**：在网页"结果"页（或从该页下载的离线 `report.html`）查看结果：
   - **总览与对照**：按结论筛选的航线表、单条航线的"计划 / VAMSYS / 建议 / FR24"对照、与上次运行的差异、汇总（含机队与机场审计）。
   - **筛选与导出**：可筛"去回程缺失"的航线；任何筛选结果都能在浏览器里导出为 CSV（离线报告也行）。
   - **班期与"FR24 执行"日历**：班期用一至日七个小格显示（新增绿、删除红色划线）。详情里的"FR24 执行"是 周 × 星期 的日历格（默认近 4 周，可显示整季）：绿 = 本时段实飞，红 = 计划内未执行，虚线 = 未到日期，黄 = 其他时段实飞；底行是整季各星期在本时段的实飞天数。
   - **多排期航线**：一条航线有多个排期（如 CAO1008）时，详情列出"同航线其他时段" S1…Sn（点行切换）；日历里每班后标 Sn 表示归入哪个排期，蓝 = 其他排期实飞，黄 = 不属于任何排期。
3. **人工复核**：在结果页点"待确认"逐条核对，处理 `_待复核` CSV 里的条目（确认无误的行可合并进对应主 CSV）。
4. **按顺序在 FlightOpsDesk 导入**：
   1. `01_airports_add_*.csv`（如有）
   2. `02_routes_retire_*.csv`（停用，写 End Date）
   3. `02b_routes_retire_deferred_*.csv`（暂缓停用，确认后再导）
   4. `03_routes_update_*.csv`
   5. `04_routes_create_*.csv`
5. **回传对平**：FlightOpsDesk 同步 VAMSYS 后，在网页"数据"页上传新的 `workspaces.db`，再跑一次 `build`：结果应只剩新的变化。

说明：`CHARTER`（临时加班/包机）、`POSITIONING`（调机/测试）、`WATCH_PLAN`（计划有但近期未飞）、`HOLD` 只出现在报告里，不进 CSV。

## 6. 输出文件（`seasons/<航季>/output/<YYYY-MM-DD_HHMM>/`）

| 文件 | 内容 |
|---|---|
| `0x_*.csv` | FlightOpsDesk 导入文件，列与格式与历史文件一致（CRLF、无 BOM）；文件名末尾是行数 |
| `*_待复核_*.csv` | 需要人工确认的同格式文件 |
| `report.json.gz` / `report_detail.json.gz` | 结果页数据：表格行 / 每行详情（打开详情时才加载） |
| `report.html` | 单文件离线报告（浅色/深色）：网页"结果"页按需生成下载，或 `export --html` 写入；默认不存 |
| `decisions.json.gz` | 完整决策（gzip 压缩的 JSON；`export` 只读它，可重复导出）。旧版写的 `decisions.json` 照样能读 |
| `summary.json` / `run.log` | 数量汇总、告警 |
| `target_states.json` | 回写给抓取层的分级（同时写入缓存库） |

生效时间（停用 End Date / 新建 Start Date）默认是"运行当天的次日 00:00 北京时间"（UTC 16:00）。

## 7. 换季操作清单

1. 在网页"数据"页新建航季（如 `2027-1`），会生成只含 `[season]` 的精简 `season.toml`。
2. 上传本季三份 CAAC `（三字码）.xls`。
3. 在"设置"页调整本季配置：
   - 修改本季 `season.toml` 的 `name` 和日期（日期可不写，自动取计划 FD23/FD24 众数）；
   - 文件名不是标准的三份时修改 `plan_files`（上传时勾选"加入 plan_files"会自动加）；
   - 工作区、生效时间、Cost Index、阈值是全局设置（`settings.toml`），需要时修改；只对本季不同的，在 `season.toml` 里写同名键覆盖。
4. 机场等级或机队变化时，修改 `rules/airport_grades.toml` / `fleets.toml`（未定级机场会在报告中标记复核）。
5. 先跑 `status` 检查配置无报错，再跑 `run`。新航季首次抓取会把所有计划班号当作新目标，约 30–40 分钟。

## 8. 网页前端

浏览器界面支持查看状态、运行 fetch / build / export / run / test 并看实时日志、浏览结果、改配置和上传数据。

- **技术栈与界面**：只用 Python 标准库，无构建步骤、无外部依赖；结果页与 `report.html` 共用同一个渲染器（`vcca/web/report.js`）。界面为 Air China Virtual 风格，浅色 / 深色跟随系统（右上角可固定），手机宽度可用。
- **任务面板与提示**：任何页面右下角都有当前任务面板（进度、运行情况、日志末尾、停止、可选的浏览器通知）；任务完成时右上角提示下一步（例如抓取完成后"运行计算"，计算不会自动开始）。
- **轻量运行与缓存**：
  - 网页进程本身不做重计算：状态检查、结果数据生成、上传文件校验都在一次性的子进程（`vcca/worker.py`）里完成，子进程结束内存就全部还给系统；网页进程只读结果文件（常驻约 20 MB）。
  - CAAC 计划的解析结果缓存在 `$VCCA_HOME/cache/plan/`（按文件内容识别，内容一变就重新解析；只保留最近用过的 10 份）；状态检查结果缓存在 `$VCCA_HOME/state/status/`。
  - 旧版产生的运行目录（每个约 13 MB）可以用 `vcca_plan.py compact-runs --write` 无损压缩到约 1.5 MB。
- **生产运行与账号**：生产环境由 gunicorn 运行 `vcca.webapp:application`（见 deploy/）；账号用 `vcca_plan.py web-user set 名字` 创建（存在 `$VCCA_HOME/state/users.toml`，PBKDF2 哈希，不存明文）。

| 页面 | 内容 |
|---|---|
| 概览 | 航季与周次、"同步流程"五步（准备数据、抓取、计算、导出、导入）的实际状态、待处理事项、最近一次结果、数据源（与 `status` 相同的检查） |
| 运行 | 各命令的选项（fetch 目标、export 指定运行）、实时日志（按级别筛选、查找、下载）、进度与剩余时间、**停止**（fetch 会保存进度）、任务历史 |
| 结果 | 运行列表与结果对比 → 单次运行：按结论筛选、搜索（`/`）、去回程缺失筛选、选列、列表与详情并排（可拖动分隔条，↑↓ 切换、Esc 关闭）、FR24 日历、差异、汇总（含机队与机场审计）、导出当前筛选为 CSV；筛选与选中行保存在链接里；"下载"菜单按 FlightOpsDesk 导入顺序列出 CSV，另有 zip 和离线报告；重新导出 |
| 数据 | 上传 VAMSYS `workspaces.db`（只保存本工具用到的三张表，不保存 `secrets` 等；校验后替换，备份 5 份）并在下拉框选择工作区（默认选名为 vCCA 的，保存写入 `settings.toml`）；上传 CAAC 计划 `.xls`；导入 `fr24_cache.db`（校验结构后替换，备份 3 份）；新建航季 |
| 设置 | 表单（每项标明来自默认 / 全局 / 本航季，目标航司旁勾选"货运"，FR24 账户单独保存）；或直接编辑 `settings.toml` / `season.toml` / `rules/airport_grades.toml` / `rules/fleets.toml`（边改边校验，保存前自动备份，历史版本对比与恢复，Ctrl+S 保存） |
| 说明 | 日常流程与 FlightOpsDesk 导入顺序 |

**运行限制：**
- 同一时间只能运行一个任务；任务运行中不能保存配置或上传数据。任务日志保存在 `$VCCA_HOME/state/jobs/`，服务重启后仍可回看。
- 上传上限 512 MB。

## 9. 开发

开发机（包括 Windows）上用一个按上面布局准备的本地数据目录：

```powershell
$env:VCCA_HOME = "D:\vcca_dev_home"        # 含 settings.toml、seasons/、vamsys/、rules/、cache/、state/
python vcca_plan.py status
python vcca_plan.py test                    # 样本数据 tests/fixtures/home（tools/make_fixtures.py 生成），不读 $VCCA_HOME
python vcca_plan.py test --full             # 全量验收：只读使用 $VCCA_HOME 的真实数据（= VCCA_TEST_HOME，航季 $VCCA_TEST_SEASON，默认 2026-27-1）
python vcca_plan.py serve                   # http://127.0.0.1:8770/
```

- 规则文件模板在代码仓库的 `rules/`，部署时复制到 `$VCCA_HOME/rules/`。
- Windows 上网页"中断任务"只能直接结束进程（服务器上会先发 SIGINT，fetch 能保存进度）。

## 10. 常见问题

- **`status` 报配置错误**：按提示逐条修改（所有问题一次列出）；工作区未设置时到"数据"页上传 `workspaces.db` 并选择工作区。
- **抓取中断**：直接重新运行 `fetch`，已抓的不会重复。连续失败 8 次会自动停止。
- **429 限流**：工具会自动降速退避；频繁出现可把 `settings.toml` 的 `[fetch] rate_per_sec` 调低。
- **"FR24 机队页面未能更新"警告**：本次抓取照常进行，下次运行会重试。如果一直出现且提示页面结构变化，说明 FR24 改版了（解析在 `vcca/fr24_client.py` 的 `parse_fleet_page` / `parse_airline_directory`）。
- **登录失败**：检查网页「配置 → 设置 → FR24 账户」（没填时用 `/etc/vcca/vcca.env` 的 `FR24_USER` / `FR24_PASSWORD`）；删除 `$VCCA_HOME/state/fr24_session.json` 可强制重新登录。
- **"去向核账"失败**：`build` 会报错并停止导出，说明有 VAMSYS 航线没有去向或重复去向，属于程序问题，需要修代码。
- **CSV 自检失败**：`export` 不写 CSV、退出码 1，并列出问题（如机队 ID 不存在、缺机场）。
