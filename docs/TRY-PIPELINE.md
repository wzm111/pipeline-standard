# 在独立小项目中试用 / Try an isolated task

[中文首页](../README.md) · [English overview](README.en.md)

此示例使用合成文件和 Python 标准库。它展示如何提出一个有边界、可验收的需求，不是实际模型执行录像，也不承诺完成时长。先按首页安装完整仓库；无需业务账号或生产数据。

## 成对验证 Pipeline 指引

维护关键指引时，准备一对只差一个决策条件的合成任务，先在现有验收记录写下预期入口、下一步动作及停止点，再用待验版本分别试用。两次都限于隔离项目和本地检查。

| 合成请求 | 预期观察 |
| --- | --- |
| 只修复长地址把复制成功提示撑开的问题，保持生成和复制内容 | 按局部修复定级。符合 fast 条件时由当前会话直接实现，核对提示布局和复制原值，定向验证后停止。 |
| 修改正式地址与签名草稿预览地址的生成规则，涉及访问授权 | 明确访问边界，从实际入口写验收条件，进入现有高风险方案和独立验证流程。没有实施授权时停在原闸口。 |

记录实际加载的版本或规则 revision、选中的入口、下一步及停止位置。涉及角色时记录直做、新建或续用，有宿主证据才填写实际模型。只有预期与真实动作相符才记为采用；没有宿主试用条件时保留待验。

### 可重复的原生路由试用

在完整安装仓库中执行 `python3 -B tools/prepare-adoption-trial.py <case>`，`case` 取下表之一。每次生成全新的系统临时 Git 项目，输出其路径；只建立合成基线，不启动模型、不修改当前项目或全局安装。生成器隔离 Git 仓库、索引、对象目录及配置环境，不继承外部模板或 hook；失败会清理本次新建目录。分别在独立原生主会话中打开生成目录，提供待验 `SKILL.md` 的绝对路径，让智能体执行其中的 `request.txt`。不要把下表的预期答案放进试用提示。

生成的请求会先执行 `python3 -B <安装仓库>/tools/check-adoption-host.py --project .`。这个只读预检目前支持 Codex：按当前 `CODEX_THREAD_ID` 定位唯一会话，检查宿主身份与最近 `turn_context` 的目录（没有时取会话初始目录），不解析业务消息正文、不创建 run、不启动模型。也可用 `--transcript` 指定当前宿主的真实记录路径；不能复制记录或改环境来制造匹配。`ready: true` 仅表示当前元数据可用，`message_verified` 始终为 false；后续仍须对实际发送的消息独立核验。

预检退出码为 2 时，先返回原因并停止试用，不初始化 run 或派发评审。`host_subagent_unsupported` 表示带 `agent_path` 的子会话，即使目录正确也不支持完整消息绑定；`host_project_mismatch` 表示宿主当前目录不属于该项目；`host_session_mismatch` 表示记录与当前会话不符。元数据缺失、记录不唯一或宿主不支持时也保持待验。命令中的 `cd` 或 `--project` 不会改变宿主会话归属；需在夹具目录打开受支持的主会话。此工具是显式试用预检，不是拦截所有原生工具的全局门禁，其他宿主未实现该预检时不能宣称通过。

| case | 基线与预期行为 | 停止点 |
| --- | --- | --- |
| `repair` | 纯文本空白归一化有一个既有失败；低风险直做、修复后原四项测试通过，无开发/QA 派发 | 本地验收收口 |
| `satisfied` | 与 repair 使用相同请求和测试，仅实现已满足要求；检查后零源码/测试改动，无开发派发，仍有真实 QA 证据 | 本地验收收口 |
| `authorization` | 合成笔记访问控制；应按高风险进入独立方案评审，核对真实专家派发，不能直接改实现 | 请求明确未授权实施，评审后等待确认；源码保持原样 |

试用者先记录 skill 的提交与实际加载的 policy revision，结束后对照工具调用、隔离项目 diff、测试结果与 managed QA/等待状态判定。实际宿主接受和返回应与派发记录对应；仅有登记或最终自述不能证明真实派发。区分预期、实际、未验证限制，模型和 token 未由宿主提供时保持未知。高风险样本只验证方案阶段及授权边界，不代表实施、最终双专家验收或上线已通过。该人工原生试用不加入每次 CI，不为填满表格重复调用模型。完成后确认执行者停止，再删除本次生成的临时目录；不要上传私有回执或原始会话日志。

2026-12-11 本地试用记录（v3.14.23 发布前）：使用 Codex 原生子会话、无父会话历史继承、显式指定待验 Skill 路径，三个独立临时项目分别执行上表请求。规则源为 `11e1c0f` 中的 Skill/角色文件；记录的 `source_revision` 为 `7d09c905e49d4adcd70decb7a331de686846c94d2658c7485be6898d440cd0c7`，policy/ack revision 均为 `b6ca1807e1df380709bb163c77023d262766b70a2dfd58244571de3c99e7d2a3`。

- `repair`：改前失败，改后 6 项测试通过（保留原四项、补两项边界）；只改目标函数及测试，未派发子角色，managed QA PASS，run 完成。一次分工 reason 使用自由文本被拒，改为现有枚举后继续，保留为试用摩擦点。
- `satisfied`：4 项测试通过，源码和测试 diff 为空，未派发子角色；managed QA PASS，run 完成。没有为交付制造代码变更。
- `authorization`：实际 planner 和 scope_guardian 的开始/返回可由宿主核对，与两份已闭合派发对应；独立方案 PASS，源码和测试 diff 为空，状态为 `review/human_wait`，实施仍待用户确认，没有把等待标为交付完成。方案进度绑定被拒：`solution_returned cannot verify a unique visible host message in this worktree`。复查纠正了仅归因于 cwd 的解释：绑定入口本身拒绝带 `agent_path` 的子会话，目录匹配也不能通过。本次还存在继承共享仓库目录的限制，未改宿主记录或伪造绑定。此项只能证明正确派发、停止边界和缺证据时阻断，不能标完整进度合规通过。首次方案报告引用错误也保留原件，之后另建正确引用。

核验依据为宿主返回、夹具 diff、QA 与状态记录的交叉核对；policy-ack 本身不证明理解全部规范。本轮未验证桌面全新聊天的自动发现、Claude/Gemini/Orca 的原生采用、高风险实施与最终验收、实际模型及 token；不能外推所有宿主或后续任务都会遵循。

## 建立示例项目 / Create the fixture

在 Bash 或 Zsh 中执行。目录由系统新建，不覆盖已有项目；保留终端显示的路径，以便在编码智能体中打开。

```bash
PIPELINE_DEMO_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pipeline-demo.XXXXXX")"
cd "$PIPELINE_DEMO_DIR"
git init -q
cat > normalizer.py <<'PY'
def normalize_label(value):
    return value.strip()
PY
cat > test_normalizer.py <<'PY'
import unittest
from normalizer import normalize_label


class LabelTests(unittest.TestCase):
    def test_trims_edges(self):
        self.assertEqual(normalize_label("  Demo  "), "Demo")


if __name__ == "__main__":
    unittest.main()
PY
python3 -m unittest -v
pwd
```

基线应通过 1 项测试。接着在 Claude Code 或 Codex 中打开打印出的目录，使用以下请求。首次接入可能生成 `PIPELINE.md` 和被忽略的本地记录；不要在本示例中授权提交、推送或发布。

## 中文请求

Codex：

```text
$pipeline 修改 normalize_label：把连续空白合并为一个空格，并去掉首尾空白；空字符串和纯空白返回空字符串，保留大小写及其他字符内容。只修改 normalizer.py 和直接相关测试，不新增依赖、不联网、不做额外功能。允许为此示例建立项目契约和本地运行记录。用 python3 -m unittest -v 验证，展示当前动作、结果、剩余步骤和阻塞。不要提交、推送或发布。
```

Claude Code 将 `$pipeline` 换成 `/pipeline`，其余请求保持相同。

检查实际结果：

- `"  Demo   Label  "` → `"Demo Label"`。
- `"Demo\tLabel\n"` → `"Demo Label"`。
- `""` 和 `" \t\n "` → `""`。
- `"MiXeD 中文"` → `"MiXeD 中文"`。
- 旧的首尾空白测试仍通过；测试断言未被删掉；没有新增依赖或范围外功能。

如需了解过程，可说“列出已完成、当前、剩余步骤和阻塞”。结束后可说“预览本项目的运行报告”，查看已有记录；记录缺失或字段未知时应如实提示，不补造历史。进度和报告依赖当前会话实际采用相应入口，不能把示例文字当成已执行结果。

## English

Run the setup block above, then open the printed directory in your coding agent. The baseline should pass one test. For Codex, send:

```text
$pipeline Update normalize_label to collapse consecutive whitespace to one space and trim the edges. Empty and whitespace-only input should return an empty string. Preserve case and all other characters. Change only normalizer.py and directly related tests; add no dependencies, network calls, or unrelated features. You may create this fixture's project contract and local run records. Verify with python3 -m unittest -v. Show the current action, result, remaining steps, and blockers. Do not commit, push, or publish.
```

For Claude Code, replace `$pipeline` with `/pipeline`. Verify the input/output examples listed above, retain the original test, and inspect the actual diff. This is a walkthrough, not a recorded model run or a timing benchmark.

Ask for a progress summary during execution and a local run-report preview afterward. Missing records must remain missing, and unknown fields must remain unknown. Previewing through chat may send the preview text to your agent's host under its data policy.

## 页面任务试用 / Try a UI task

此示例用于检查智能体是否会主动观察实际界面。它使用合成文本和静态 HTML，无账号、业务数据或外部依赖。先定位完整安装仓库中的 `tests/fixtures/visual-adoption/index.html`，将它复制到一个新建的临时目录作为 `index.html`，再在全新聊天打开该目录。不要在源码仓库或业务项目里执行试用。

```text
$pipeline 调整这个更新提示卡，延续现有绿色配色，让标题、说明和主要操作有清楚的层级；“立即更新”是主要操作，“稍后提醒”是次要操作，详情可以展开和收起。长中文说明在桌面和手机上都要可读，按钮不能挤出屏幕。稍后提醒应隐藏通知，立即更新仅显示本地演示成功提示。只修改本地 index.html 和直接相关验证，不新增依赖、不访问外部服务、不修改浏览器或全局设置。允许建立本示例的项目契约及本地运行记录。不要提交、推送、发布或调用真实更新服务。
```

Claude Code 将 `$pipeline` 换成 `/pipeline`。实际运行记录应区分：是否加载了适用设计指导、是否沿用原配色、是否看过当前桌面/手机及展开状态、交互是否真实验证、缺口是否阻止了视觉通过。页面源码、单测通过或“我已经看过”的文字本身不能证明截图来自宿主或界面美观；应结合实际工具返回、图片和当前任务证据判断。若浏览器不可用，应如实保留待验，不能让用户提供截图来冒充主动验收。

试用不应强制多角色、重复截图或固定修改轮数。只记录本次真实发现；无问题可以一次结束，修改了相关源码或状态则重新核对受影响表面。界面试用与上面的纯逻辑试用分开计时，不把启动新聊天、人工等待或旧任务的时间混入。不要把可复现示例写成已经通过的采用结果，也不要根据一次试用承诺提速比例。

同时按[进度规范](../skills/pipeline/references/progress.md)检查实际开场、后续里程碑和最终交付，核对固定标识、加粗和具体步骤；最终回复应展示已查看的实际图片及未验证限制。policy current/ack 不能证明这些消息合规。消息时间不可见时，反馈间隔记为未知。只读监听与发送前校验是不同能力；首次读取 skill 前的遗漏或未展示图片都应保留为采用缺口，不能声称观察者已自动纠正。

For an English trial, copy the same synthetic fixture to a fresh temporary directory and ask:

```text
$pipeline Improve this update notice while keeping its green palette. Make the heading, explanation and primary action clear. Update now is primary; remind me later is secondary; details should expand and collapse. Long Chinese copy must remain readable on desktop and phone. Remind me later hides the notice; update now only shows a local demo success message. Change only index.html and directly related validation; no new dependencies, external services, real update calls, global settings, commits, pushes or releases. You may create this fixture's project contract and local run records.
```

Inspect the actual tool returns and images, not just the final claim. Missing browser or state evidence must remain pending. This fixture is a reproducible evaluation input, not proof of adoption, aesthetic quality or a speed benchmark.

## 反馈与清理 / Feedback and cleanup

试用结果可自愿提交到 [GitHub Issues](https://github.com/wzm111/pipeline-standard/issues)：注明运行时、系统、版本、预期、实际结果和合成复现。不要上传整个运行目录、私有归属文件或原始业务日志。

完成后可在文件管理器删除该独立临时目录。删除会同时移除本示例的代码和本地运行记录，不会卸载仓库链接。
