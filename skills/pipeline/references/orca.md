# Orca 运行时说明

本文件定义 Orca 多工作树/多智能体宿主的执行映射；流程、artifact、闸口与打回上限以父级 `SKILL.md` 为准。

## 安装与触发

- 全局安装：`bash install.sh --orca`（软链接到 `~/.agents/skills/pipeline`）；也可在工作区 `.agents/skills/pipeline` 建立指向仓库 `skills/pipeline` 的软链接。不要只复制 `SKILL.md`，脚本依赖仓库内的 `agents/` 与 `templates/`。
- 在 Orca 会话中显式激活 `pipeline` skill 或描述需求即可启动；简单任务主会话直做，复杂任务按 `standard.md` 委派必要角色。

## 角色委派与模型解析

- 用 `python3 <runner> paths --project <项目根>` 获取角色规则绝对路径（`agents/pipeline-*.md`），不要猜测相对路径。
- 委派方式：
  - 同工作区轻量委派可使用当前会话原生子 agent。
  - 需要独立 worktree、跨智能体（如 Claude / Codex / Gemini 协作）或并行修改时，按 Orca `orchestration` 方式派发 worker，并明确共享文件归属与合并边界。
  - 仅传角色规则与 `base`/`run`/差量路径及结构化结论，不转发长对话。
- 模型解析：每次创建子 agent 或 worker 前运行 `resolve-models.py --runtime orca --project <项目根> --role <角色> --compact`。默认全部角色为 `inherit`；需要宿主能力校验时传 `--host-evidence`，使用返回的 `launch_plan.parameters`。未返回实际模型时记 `unknown`。
- 实际派发边界仍按 [角色派发边界](role-dispatch.md) 执行 `begin → 宿主调用 → accepted → complete`；全程直做收口用 `confirm_direct`。

## 安全与运行边界

- Orca 宿主本身不自动启用 Claude Code 的 `PreToolUse` 硬拦截 hook（除非具体 worker 为已配置 hook 的 Claude Code）。每次写入前必须对照已读的 `PIPELINE.md` ⑤ 节核对白名单/禁区；高风险改动写项目文件前按 [实施门禁](review.md#记录与门禁) 调用 `write-preflight`，并在最终报告中如实说明实际防护层级。
- 跨 worktree 并行时遵守单活动 run 与锁归属规则，不自动认领或清理其他工作树的 `.active`。
- 全局安装、外部仓库 clone 与项目外写入始终先请求用户授权。
- 终止、异常或用户中止时，更新 `runs/<run_id>.json`，确认所有执行者停止及锁归属后再清理自己的 `.active`。
