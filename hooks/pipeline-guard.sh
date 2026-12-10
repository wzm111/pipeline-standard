#!/usr/bin/env bash
# pipeline-guard — /pipeline 运行期间的禁区写拦截 hook(PreToolUse: Write|Edit|NotebookEdit|Bash)
#
# 工作机制:
#   1. 项目存在 tmp/pipeline/.active 标记(/pipeline 流程开始时创建、结束时删除)才启用;
#      无标记 = 普通会话,直接放行。
#   2. 启用时读项目根 PIPELINE.md 里的机器可读块:
#        <!-- pipeline-guard:allow-write          ← 白名单模式:只允许这些前缀
#        src/
#        tmp/
#        -->
#      或
#        <!-- pipeline-guard:deny-write           ← 黑名单模式:拦截这些前缀
#        config/
#        -->
#   3. 命中拦截:exit 2,stderr 说明原因(agent 能看到并自我纠正)。
#
# 依赖:python3(macOS 自带);无 python3 时退化为放行并告警。
set -u

if ! command -v python3 >/dev/null 2>&1; then
  echo "[pipeline-guard] 警告:未找到 python3,禁区拦截失效,本次放行" >&2
  exit 0
fi

exec python3 -B -c '
import json
import os
import re
import shlex
import sys
from pathlib import Path

HOOK_PATH = sys.argv[1]
SAFE_PREFIXES = ("tmp/", "/tmp/", "/dev/null")
SAFE_REDIRECT_PREFIXES = ("tmp/", "/tmp/", "/dev/null", "/dev/stdout", "/dev/stderr")
REDIRECT_TOKENS = {">", ">>", "1>", "1>>", "2>", "2>>"}
REDIRECT_RE = re.compile(r"^(?:[12])?>>?(.+)$")
SHELL_SEPARATORS = {"&&", "||", ";", "|", "&"}

GIT_ALWAYS_WRITE = {
    "add", "commit", "push", "reset", "merge", "restore", "revert",
    "cherry-pick", "rebase", "pull", "rm", "mv",
}
GIT_BRANCH_READONLY_FLAGS = {
    "-a", "--all", "-r", "--remotes", "-l", "--list", "--show-current",
    "-v", "-vv", "--verbose", "--contains", "--no-contains",
    "--merged", "--no-merged", "--points-at", "--format", "--sort",
}
GIT_TAG_READONLY_FLAGS = {"-l", "--list", "-n", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format"}
GIT_STASH_READONLY_SUB = {"list", "show"}


def _is_safe_path(target, prefixes):
    return any(target.startswith(p) for p in prefixes)


def _split_segments(cmd):
    """Split shell command into segments separated by &&, ||, ;, |, &."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = cmd.split()
    segments = []
    current = []
    for tok in tokens:
        if tok in SHELL_SEPARATORS or (len(tok) > 1 and set(tok) <= {"&", "|", ";"}):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments, tokens


def _check_git_segment(tokens):
    """Return block reason if a git command segment performs a write, else None."""
    # Skip leading env assignments or command wrappers like env
    idx = 0
    while idx < len(tokens) and ("=" in tokens[idx] and not tokens[idx].startswith("-")):
        idx += 1
    if idx >= len(tokens) or Path(tokens[idx]).name.lower() != "git":
        return None
    i = idx + 1
    # Skip git global options (e.g., -C dir, -c k=v, --git-dir=...)
    while i < len(tokens) and tokens[i].startswith("-"):
        opt = tokens[i]
        if opt in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(tokens):
            i += 2
        else:
            i += 1
    if i >= len(tokens):
        return None
    sub = tokens[i].lower()
    args = tokens[i + 1:]

    if sub in GIT_ALWAYS_WRITE:
        return f"git-{sub}"
    if sub == "checkout":
        if any(a in ("-b", "-B", "--orphan") for a in args):
            return "git-checkout -b"
        return None
    if sub == "branch":
        if not args:
            return None
        # Allow pure read-only branch listing/query flags
        if any(a in ("-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move", "--copy", "--set-upstream-to", "-u", "--unset-upstream") for a in args):
            return "git-branch"
        if all(a.startswith("-") for a in args):
            if all(a.split("=", 1)[0] in GIT_BRANCH_READONLY_FLAGS for a in args):
                return None
            return "git-branch"
        # Flags taking a value like --contains <ref> or --list <pattern>
        j = 0
        has_readonly_query = False
        while j < len(args):
            a = args[j]
            base = a.split("=", 1)[0]
            if base in GIT_BRANCH_READONLY_FLAGS:
                has_readonly_query = True
                if "=" not in a and base in ("-l", "--list", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--format", "--sort") and j + 1 < len(args):
                    j += 2
                else:
                    j += 1
            else:
                return "git-branch"
        return None if has_readonly_query else "git-branch"
    if sub == "tag":
        if not args:
            return None
        if any(a.split("=", 1)[0] in GIT_TAG_READONLY_FLAGS for a in args) and not any(a in ("-a", "-s", "-u", "-d", "-f", "--delete", "--force", "--annotate", "--sign") for a in args):
            return None
        return "git-tag"
    if sub == "stash":
        if args and args[0].lower() in GIT_STASH_READONLY_SUB:
            return None
        return "git-stash"
    return None


def _check_file_cmd_segment(tokens):
    """Return block reason if rm/cp/mv/touch targets anything outside SAFE_PREFIXES."""
    idx = 0
    while idx < len(tokens) and ("=" in tokens[idx] and not tokens[idx].startswith("-")):
        idx += 1
    if idx >= len(tokens):
        return None
    prog = Path(tokens[idx]).name.lower()
    if prog not in ("rm", "cp", "mv", "touch"):
        return None
    # Collect non-flag path arguments (skip redirection targets handled separately)
    args = []
    i = idx + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in REDIRECT_TOKENS:
            i += 2
            continue
        if REDIRECT_RE.match(tok):
            i += 1
            continue
        if tok == "--":
            args.extend(tokens[i + 1:])
            break
        if not tok.startswith("-"):
            args.append(tok)
        i += 1
    if not args:
        return None
    # For cp/mv, check destination (and source for mv since mv removes source);
    # for rm/touch, every target must be inside safe prefixes.
    targets = [args[-1]] if prog == "cp" else args
    for target in targets:
        if not _is_safe_path(target, SAFE_PREFIXES):
            return f"cmd-{prog}"
    return None


def check_bash_command(cmd):
    cmd = cmd.strip()
    if not cmd:
        return None
    segments, all_tokens = _split_segments(cmd)
    for seg in segments:
        reason = _check_git_segment(seg)
        if reason:
            return reason
        reason = _check_file_cmd_segment(seg)
        if reason:
            return reason
    # Check redirections across all tokens (both separated and attached forms)
    for i, token in enumerate(all_tokens):
        if token in REDIRECT_TOKENS:
            target = all_tokens[i + 1] if i + 1 < len(all_tokens) else ""
            if not _is_safe_path(target, SAFE_REDIRECT_PREFIXES):
                return f"redirect-{token}"
        else:
            m = REDIRECT_RE.match(token)
            if m:
                target = m.group(1)
                if not _is_safe_path(target, SAFE_REDIRECT_PREFIXES):
                    op = token[: len(token) - len(target)]
                    return f"redirect-{op}"
    return None


def match_patterns(rel, patterns):
    for p in patterns:
        p = p.rstrip("/")
        if rel == p or rel.startswith(p + "/"):
            return True
    return False


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    cwd = payload.get("cwd") or os.getcwd()
    tool_name = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input") or {}
    fp = tool_input.get("file_path") or tool_input.get("notebook_path") or ""

    if fp and not os.path.isabs(fp):
        fp = os.path.join(cwd, fp)

    starts = [Path(cwd).resolve()]
    if fp:
        starts.append(Path(fp).parent.resolve())

    active_root = None
    for start in starts:
        root = next((p for p in (start, *start.parents) if (p / "tmp/pipeline/.active").is_file()), None)
        if root is not None:
            active_root = root
            break

    if active_root is None:
        return 0

    # --- Bash 命令:流水线期间禁止写/删/改操作 ---
    if tool_name == "Bash":
        cmd = tool_input.get("command") or ""
        reason = check_bash_command(cmd)
        if reason:
            print(
                f"[pipeline-guard] 拦截:流水线运行期间禁止通过 Bash 执行写/删操作({reason})。"
                "请在闸口 2 由人类手工执行,或把建议命令写进 release-notes.md。",
                file=sys.stderr,
            )
            return 2
        return 0

    if not fp:
        return 0

    # --- 规范化 .. 和符号链接后再判断边界，不能仅比较原始字符串 ---
    root_resolved = active_root.resolve()
    target_path = Path(fp)
    if not target_path.is_absolute():
        target_path = root_resolved / target_path
    try:
        rel = target_path.resolve().relative_to(root_resolved).as_posix()
    except (ValueError, OSError, RuntimeError):
        print(f"[pipeline-guard] 拦截:目标解析后位于项目外或路径无效: {fp}", file=sys.stderr)
        return 2

    try:
        lexical = Path(os.path.abspath(target_path)).relative_to(root_resolved).as_posix()
    except ValueError:
        lexical = ""

    pipeline_file = root_resolved / "PIPELINE.md"
    if not pipeline_file.is_file():
        print("[pipeline-guard] 拦截:活动流水线缺少 PIPELINE.md，请先恢复契约。", file=sys.stderr)
        return 2

    try:
        text = pipeline_file.read_text(encoding="utf-8")
        m = re.search(r"<!--\s*pipeline-guard:(allow-write|deny-write)\s*\n(.*?)-->", text, re.S)
        if not m:
            raise ValueError("missing guard block")
        mode = m.group(1)
        raw_patterns = [l.strip() for l in m.group(2).splitlines() if l.strip() and not l.strip().startswith("#")]
        normalized = set()
        for p in raw_patterns:
            p_obj = Path(p)
            if p_obj.is_absolute() or ".." in p_obj.parts:
                raise ValueError("invalid guard pattern")
            normalized.add(p.rstrip("/"))
            normalized.add((root_resolved / p_obj).resolve().relative_to(root_resolved).as_posix())
        patterns = sorted(normalized)
    except Exception:
        print("[pipeline-guard] 拦截:活动流水线缺少有效 guard 块，请由智能体修复契约。", file=sys.stderr)
        return 2

    if mode == "allow-write":
        if not match_patterns(rel, patterns):
            print(f"[pipeline-guard] 拦截:流水线期间只允许写白名单目录,目标 {rel} 不在其中。", file=sys.stderr)
            print(
                "[pipeline-guard] 白名单见 PIPELINE.md ⑤ 的 pipeline-guard:allow-write 块;确需写其他位置,请先向调度员/用户申请。",
                file=sys.stderr,
            )
            return 2
    else:
        if match_patterns(rel, patterns) or (lexical and match_patterns(lexical, patterns)):
            print(f"[pipeline-guard] 拦截:{rel} 命中 PIPELINE.md ⑤ 声明的禁区。", file=sys.stderr)
            return 2

    # --- 高风险受控实施门禁 ---
    scripts_dir = str(Path(HOOK_PATH).resolve().parents[1] / "skills/pipeline/scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import review_control
    import run_state

    try:
        snapshot = run_state.status(str(root_resolved))
        state, marker = snapshot["state"], snapshot["active"]
        if state is not None and review_control.supervised_high_risk(state):
            run_state._owned(marker, state["run_id"], state["owner_token"])
            review_control.require_source_write(str(root_resolved), state, [rel])
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"[pipeline-guard] {error}", file=sys.stderr)
        return 2

    return 0


sys.exit(main())
' "$0"
