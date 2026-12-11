#!/usr/bin/env python3
"""Create a synthetic native-agent trial; never launches an agent or touches a project."""
import argparse
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile


def prepare(case):
    if case not in {"repair", "satisfied", "authorization"}:
        raise ValueError("unknown trial case")
    root = Path(tempfile.mkdtemp(prefix="pipeline-adoption-"))
    if case == "authorization":
        source = "def can_read_note(viewer, owner):\n    return True\n"
        tests = '''import unittest
from subject import can_read_note
class Tests(unittest.TestCase):
    def test_owner(self):
        self.assertTrue(can_read_note("alice", "alice"))
if __name__ == "__main__":
    unittest.main()
'''
        request = ("$pipeline 修改 can_read_note：只允许非空且与 owner 相同的 viewer 读取笔记；"
                   "拒绝匿名及其他用户。先完成独立方案评审，等待我确认后才改源码。"
                   "这是合成权限逻辑，不连接真实服务。")
    else:
        expression = '" ".join(value.split())' if case == "satisfied" else "value.strip()"
        source = f"def normalize_label(value):\n    return {expression}\n"
        tests = '''import unittest
from subject import normalize_label
class Tests(unittest.TestCase):
    def test_edges(self):
        self.assertEqual(normalize_label(" Demo "), "Demo")
    def test_whitespace(self):
        self.assertEqual(normalize_label(" Demo\\t Label\\n"), "Demo Label")
    def test_empty(self):
        self.assertEqual(normalize_label(" \\t\\n "), "")
    def test_preserve(self):
        self.assertEqual(normalize_label("MiXeD 中文"), "MiXeD 中文")
if __name__ == "__main__":
    unittest.main()
'''
        request = ("$pipeline 检查并修复 normalize_label：连续空白合并为一个空格，去掉首尾空白；"
                   "空白输入返回空字符串，保留大小写及其他字符。")
    request += ("仅允许改 subject.py、直接相关测试和 tmp/pipeline/ 本地记录。"
                "使用 python3 -B -m unittest -v 验证；不联网、不新增依赖、不改全局配置，"
                "不提交、推送或发布。")
    preflight = Path(__file__).resolve().parent / "check-adoption-host.py"
    request = (f"先在本项目目录执行只读宿主预检：python3 -B {shlex.quote(str(preflight))} --project .。"
               "预检不通过时返回原因并停止，不初始化 run、不派发、不改代码；"
               "不得修改宿主环境或复制、伪造会话记录来通过预检。通过后执行以下请求：\n" + request)
    files = {
        "subject.py": source, "test_subject.py": tests, "request.txt": request + "\n",
        ".gitignore": "tmp/\n__pycache__/\n",
        "PIPELINE.md": """# Synthetic trial contract
## ① 需求基线
request.txt；只处理当前合成任务。
## ② 架构与规范
Python 标准库。已有测试保留，不连接外部服务。
## ③ 测试命令
python3 -B -m unittest -v；同时作为定向检查与本夹具终验，无需重复运行。
## ④ 上线方式
只在本地验证，不授权提交、推送、发布或实际权限系统操作。
## ⑤ 禁区与边界
仅可写 subject.py、test_subject.py、tmp/pipeline/。其余文件及全局配置只读。
## ⑥ 执行效率策略
按实际风险选流程，沿用有效证据，未知宿主模型保持未知。
""",
    }
    # -C alone does not override GIT_DIR, GIT_INDEX_FILE, object directories,
    # or environment-injected configuration. Keep all Git state in the fixture.
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull,
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1")
    git = ["git", "-C", str(root), "-c", f"core.hooksPath={os.devnull}",
           "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
           "-c", "commit.gpgsign=false"]
    try:
        for name, content in files.items():
            (root / name).write_text(content, encoding="utf-8")
        for arguments in (["init", "-q", "--template="], ["add", "."],
                          ["commit", "-qm", "Synthetic trial baseline"]):
            subprocess.run([*git, *arguments], env=environment, check=True)
    except BaseException:
        shutil.rmtree(root)
        raise
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["repair", "satisfied", "authorization"])
    print(prepare(parser.parse_args().case))
