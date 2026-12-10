---
name: pipeline
description: 对话式研发流水线：描述需求即可按风险开发、测试与验收；也可初始化项目、配置角色模型、查看设置或继续上次任务。Claude Code 用 /pipeline，Codex 用 $pipeline；项目契约由智能体维护。
---

# 研发流水线编排

用户显式输入 `/pipeline <任务描述>`（Claude Code）或 `$pipeline <任务描述>`（Codex）。简单任务主会话直做；复杂任务按需委派必要角色并应用已配置模型（不因属于 `standard` 就一直直做）；`thorough` 使用完整角色链。

## 运行时边界

- **Claude Code**：使用已注册的 `pipeline-*` agents、team 直聊与 `PreToolUse` hook。
- **Codex**：先读 [Codex 运行时说明](references/codex.md)，委派用原生子 agent 与 follow-up；写前对照 `PIPELINE.md` ⑤ 节校验，不宣称具备 Claude 的机器级 hook。全局安装、外部 clone 与项目外写入始终先请求授权。
- **Gemini**：先读 [Gemini 运行时说明](references/gemini.md)，委派用原生子 agent 与 `--runtime gemini` 模型解析；写前对照 `PIPELINE.md` ⑤ 节校验，不宣称具备 Claude 的机器级 hook。
- **Orca**：先读 [Orca 运行时说明](references/orca.md)，委派用原生子 agent 或 Orca worker 与 `--runtime orca` 模型解析；写前对照 `PIPELINE.md` ⑤ 节校验，并如实报告实际防护层级。
- **共用约定**：档位、artifact、打回上限、git 写边界与脚本入口一致。

## 意图路由

用户无需记忆参数、角色或配置（兼容原有 flags）。先判意图，只进对应入口，不把多条链路串行执行：

| 用户意图 | 入口与动作 | 关键边界 |
| --- | --- | --- |
| 初始化/接入、配模型/换模型/恢复继承、查设置/帮助 | 读 [对话操作](references/interaction.md)，必要时读 [模型配置](references/models.md) | 不启动研发 run、不建 `.active`、不移除已有锁 |
| 续跑、进度、停止、修复中断、跨 Agent 交接 | 读 [运行与恢复](references/operations.md)（交接用 `handoff-read`/`handoff-save`） | 只读状态不新开 run；明确续跑不重复问 |
| 预览运行报告、查看/对比本地记录 | 读 [运行记录](references/audit.md)：单项目用 `preview`，多项目用 `scan-projects` | 只读白名单技术摘要；不新建 run、不写出副本或上传 |
| 提交/发布刚完成的需求 | 走 [已验收候选发布](references/delivery.md#已验收候选直接发布) | 复用有效验收，不重启规划；门禁失败不扩成开发修复 |
| 只梳理需求 | 先查代码、术语表、决策记录与实际行为；仅确认仍无法查明的歧义 | 交付已确认事项与待决问题即收口 |
| 只调研 | 按 [外部调研的依据](references/standard.md#外部调研的依据) 核对来源、版本与待验项 | 交付结论即收口（指定路径时落盘） |
| 只整理方案 | 写清目标、范围、本轮不做项、验收与待决；外部事实附来源/版本；跨会话关键待决记 [大型方案的决策交接](references/operations.md#大型方案的决策交接) | 按指定产物/位置交付即收口 |
| 只拆任务 | 按可独立验收的业务结果拆解，注明依赖与验收；多调用方分批迁移见 [大范围兼容迁移](references/standard.md#大范围兼容迁移) | 沿用方案边界，交付清单即收口 |
| 根因不明/间歇/反复故障 | 按 [复杂故障诊断](references/standard.md#复杂故障诊断) 建复现与验证证据 | 严格按本次授权范围诊断或修复 |
| 页面交互/状态流转方案分歧 | 按 [小原型验证方案](references/standard.md#用小原型验证方案) 明确问题与判断条件 | 正式验收仍用实际实现与证据 |
| 准备 PR | 按 [PR 的变更证据与合入说明](references/delivery.md#pr-的变更证据与合入说明) 复用已有证据 | 高风险改动说明影响面与回退边界 |
| 核验外部工单/PR | 按 [外部工单与 PR 核验](references/review.md#外部工单与-pr-核验) 核对事实与影响面 | 按本次授权推进 |
| 只审查架构 / 只审查代码 | 架构读 [只读架构评审](references/review.md#只读架构评审)；代码读 [需求与实现核对](references/review.md#核对需求与实现) | 固定基线/候选与需求来源，报告后收口 |
| 开发需求 | 进入下方「启动与档位」流程 | 零配置自动选档；有现成方案与任务时直接沿用 |

## 横切约束

- **提问与沟通**：只问无法从项目推断且影响结果的关键问题，每轮尽量一个并给简短建议；用「已完成、剩余、需要你决定」汇报，不让用户去内部报告里找答案。
- **可见进度**：按 [可见进度](references/progress.md) 使用固定图标与加粗状态标签（有状态用 `progress --format text`，自写关键进度先用 `progress_feedback.py --draft`）。阶段切换及时更新，长操作约 60–90 秒汇报；无宿主反馈标待核实，不虚构百分比。
- **插问与人工等待**：进行中收到进度/模型等插问，简短回答后继续原 run 与原验收；仅明确取消或不兼容新目标才替换。需用户操作才能继续时，按 `operations.md` 登记动作与验收标准后进 `human_wait`，不把用户口头回复直接当验收通过。
- **模型解析与路由**：每次创建子 agent 前必跑 `scripts/resolve-models.py`（见 `models.md`，优先级：本次 > 项目 > 本机默认 > `defaults/models.json` > 运行时默认），记录各角色来源；含 `task_routes` 时按 [任务模型路由](references/model-routing.md) 选择（仅明确 low/simple 走轻量路线）。配置模型不强制新增角色，主会话直通不切换模型。
- **UI 视觉基线**：实际改动用户可见 UI 时，设计/实现前读 [UI 设计与现有视觉基线](references/visual.md)，自动选用已可用设计 skill（无则内置最小检查）；验收前显式声明 UI 要求并登记截图、查看与复核，不要求用户先提供截图或配置，不因 UI 新增角色。
- **专家短诊断**：定向修复后同根因复测仍失败，或开发与 QA 存在具体根因冲突时，按 [专家短诊断](references/expert-advice.md) 评估按需指导（同根因最多 1 次、本任务最多 2 次）；普通失败先本地定位，原 QA 上限与人工闸口不变。

## 任务范围

- 只完成本次目标、必需配套修改与直接影响面验证；复用现有计划/`next` 说明，不另建范围文档。
- 定位/测试中发现的无关缺陷或优化机会仅简记，不自动排查、修改、派角色或扩大验收。
- 同一活动 run 承载多个用户目标/交付阶段时，按 [任务起止记录](references/operations.md) 用 `task-start`/`task-end` 分段计时；单一内聚任务不拆段，记录结束不替代 QA 或发布授权。
- 阻断验收/发布时保留失败证据并停止对应动作；需扩大实现范围必须针对该问题重新获授权，不把“发布/继续”当无限修复许可。

## 启动与档位

1. **读契约**：读取项目根 `PIPELINE.md`；不存在或为占位符时按 `interaction.md` 自动接入并继续原需求（保留用户已有规则）。同时含常规实现与高风险改动时，定级前先按 [混合风险工作](references/model-routing.md#混合风险工作先定边界) 划清可独立验收边界。
2. **初始化与状态**：先确认 `tmp/pipeline/.active` 与锁归属，禁止同项目并行两条流水线。有 Python 时优先用 `scripts/pipeline_cli.py`（`paths/start/policy-ack/check/verify/report/finish`，示例见 `standard.md`），读契约后尽早 `start` 再扫描业务，保存私有 `receipt`（不打印内容、不认领他人锁）。
   - `start` 默认启用规则版本门禁：读完适用规则后按返回的 `policy.revision` 执行 `policy-ack`（旧 run 新开 task 前也须确认，详见 `standard.md`）。
   - `start`/`task-start` 返回 `supervision`：首次正式派发前发送并登记开工消息；进入验证及返回 QA 时核对 `supervision` 与真实宿主事件（见 [可见进度](references/progress.md)）。
   - 阶段/活动变化时及时更新 `stage`/`activity`/`pending`/`next`（真实状态在 `runs/<run_id>.json`，不并行维护 `state.md`）；生命周期节点自动落盘 [安全运行摘要](references/audit.md)。复杂恢复再读 [本地状态接口](references/operations.md)。
   - 需原生浏览器验收/导出或耗时外部检查时，首次调用前读 [浏览器交接](references/browser-handoff.md) 并在实际调用点使用 `observed_checks`。
3. **自动选档**（用户显式档位优先；只允许自动升级，禁止自动降级）：
   - **fast**：单个内聚、可定向验证的低风险改动（无新依赖、迁移、公开 API/数据结构、权限/支付/安全、部署或自动提交；文件数不作硬门槛）。只读 [fast 流程](references/fast.md)。
   - **standard**（默认）：读 [standard 流程](references/standard.md)，分别判断复杂度与风险——内聚清晰则直做，跨模块耦合/多入口一致性/复杂排错/多维独立验证则委派必要角色。进入 QA 再读 [QA 循环](references/qa-loop.md)。
   - **thorough**：>10 个任务、预计 >半日、跨系统/高风险或要求完整审查。只读 [thorough 流程](references/thorough.md)；进入 QA 再读 [QA 循环](references/qa-loop.md)。
4. **升级与双专家**：`fast` 遇风险信号、复杂度超标或需自动提交时升 `standard`（高风险升 `thorough`，保留已有成果不重做）。共享逻辑影响多入口、支付/权限/数据完整性、转化埋点、跨系统交付或同类漏检复发时，按 [双专家评审](references/review.md) 使用独立方案与验证角色（managed 任务首次派发前登记）。
5. **发布快检与动态分工**：高风险开发同时承担生产上线时，首次开发派发前按 [发布可行性快检](references/delivery.md#开发前核对发布可行性) 核对发布入口与线上关键路径。开工、加目标或依赖变化时，主调度员主动评估直做/串行/2–3 路独立模块并行，按 [角色派发边界](references/role-dispatch.md) 登记决策后真实调用宿主。

## 上下文、证据与检查

- **直通零开销**：`fast`/`standard` 主会话直做时不生成 `base`/`run`/角色差量文件；首次委派才建交接包（`base.md` 记指纹/定位/写范围/测试层/上线模式，指纹未变直接复用；`run.md` 记当次摘要；角色只收路径与 `context/<role>.md` 差量）。有 Python 委派时用 [上下文缓存](references/context.md) `lookup`/`load`。写前复核 `PIPELINE.md` ⑤ 节，git 前复核 ④ 节。
- **窄范围定位**：路径不确定先用窄范围检索或 `paths` 解析真实 skill 路径，不反复猜目录；未变已读切片直接沿用，补丁优先看 `git diff`。
- **证据与检查复用**：报告与复核读 [证据与复用](references/evidence.md)（用 `run_evidence.py` 绑定本 run）。前台检查统一经 `run_checks.execute_check`（范围明确传 `impact_covered=True` 自动查复用）。多项验收或开发/QA 交接按 [检查计划](references/check-plan.md) 共享 `required_checks`，优先 `verify` 同环境执行并把关键交互排入 `layer=quick`。
- **派发与收口闭环**：实际委派须按 [角色派发边界](references/role-dispatch.md) 走 `begin → 宿主调用 → accepted → complete`（未闭合派发不能 `finish`）；全程直做收口用 `confirm_direct`。managed QA PASS 必须由当前证据核验。

## 按需加载

- 仅当当前命令缺 CLI 或缺设计 skill 时读 [依赖与 skill 自检](references/dependencies.md)；未用到的工具不探测、不安装。
- 仅在续跑、异常、CONCERNS 裁决或契约启用 webhook 时读 [运行与恢复](references/operations.md)；正常 PASS 不加载。

## 历史与度量

- 裁决：`tmp/pipeline/rulings/index.md` + `rulings/<run-id>.md`，启动时仅按需求号/文件/问题签名匹配索引，无匹配不读正文。
- 度量：结束向 `tmp/pipeline/metrics.tsv` 追加真实可观测数据（`token_usage` 不可见留空，禁止估算）。`planner` 仅读最近 5 条同档记录与最近 1 次 retro，样本 ≥3 条用中位数/P80 给 ETA，否则给宽区间并标低置信度。

## 不可变边界

- 单批测试打回最多 **3 轮**，范围评审最多 **2 轮**；到顶停报，不得酌情放行。
- 默认禁止 git 写操作与部署；仅契约 ④ 节自动提交或用户当次明确授权时执行对应动作（提交授权不扩展为推送/发布/部署）。
- 角色间只传 `base`/`run`/差量/artifact 路径与结构化结论，不转发长对话。
- 角色超时/失联只重试 **1 次**；仍失败则保存现场并报告用户。确认执行者停止及锁归属后才清理自己的 `.active`。
