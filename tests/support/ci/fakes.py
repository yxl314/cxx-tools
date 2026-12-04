# -*- coding: utf-8 -*-
"""测试替身（Fake/Stub）集中存放。

约定：替身按工具放在 ``tests/support/<tool>/fakes.py``，命名
``Fake<接口>``；测试文件里不内联定义假进程/假可执行文件生成逻辑。

所有替身只做受控返回并记录调用，不验证外部库自身的正确性。
"""

import io
import json
import os
import sys


class FakeWindowsHost(object):
    """把某个包的 ``host.is_windows`` 临时替换为指定值的上下文管理器。"""

    def __init__(self, host_module, enabled=True):
        self.host_module = host_module
        self.enabled = enabled
        self._original = None

    def __enter__(self):
        self._original = self.host_module.is_windows
        self.host_module.is_windows = lambda: self.enabled
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.host_module.is_windows = self._original
        return False


class FakeProcess(object):
    """``subprocess.Popen`` 实例的最小替身：communicate 返回受控字节。"""

    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False

    def communicate(self, input=None, timeout=None):
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True


class StubCommand(object):
    """``run_command`` 的桩：记录调用并返回受控结果。"""

    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.result


class FakeTool(object):
    """在临时目录生成可执行假工具，可编排退出码/输出/耗时/副作用。

    假工具统一记录 argv 到 ``<名字>.calls.jsonl``，测试只断言产品对它
    的调用与可观察结果，不验证任何真实外部工具的业务行为。
    """

    def __init__(self, directory, name="fake-tool", exit_code=0,
                 stdout="", stderr="", sleep=0.0, env_name=None,
                 create_dir=None, create_file=None, create_text="",
                 read_stdin=False, echo_stdin=False, replace=None,
                 fixes_yaml=None, fixes_dir=False, apply_fixes=False):
        self.directory = directory
        self.name = name
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.sleep = sleep
        self.env_name = env_name
        self.create_dir = create_dir
        self.create_file = create_file
        self.create_text = create_text
        self.read_stdin = read_stdin
        self.echo_stdin = echo_stdin
        self.replace = replace or []
        self.fixes_yaml = fixes_yaml
        self.fixes_dir = fixes_dir
        self.apply_fixes = apply_fixes
        # clang_tidy 会把配套的假 clang-apply-replacements 挂在这里。
        self.apply_tool = None
        self.calls_path = os.path.join(directory, name + ".calls.jsonl")
        self.path = self._install()

    @property
    def config_path(self):
        """返回适合嵌入 TOML 字符串的路径（统一正斜杠）。

        Windows 的绝对路径含反斜杠，直接放进 TOML basic string 会被当成
        反斜杠转义而解析失败；配置里一律用正斜杠，执行时仍用原生 path。
        """
        return self.path.replace("\\", "/")

    @classmethod
    def clang_format(cls, directory, replace=None, echo_stdin=True,
                     exit_code=0, stderr=""):
        """构造假 clang-format：把 stdin 按 replace 列表改写后回写。"""
        return cls(directory, "clang-format", exit_code=exit_code,
                   stderr=stderr, read_stdin=True, echo_stdin=echo_stdin,
                   replace=replace)

    @classmethod
    def clang_tidy(cls, directory, fixes_yaml, exit_code=0, stderr="",
                   apply_exit_code=0, apply_stderr=""):
        """构造假 clang-tidy，并在同目录装上配套的假合并工具。

        产品用官方 ``clang-apply-replacements`` 合并导出的 fix；假合并工具
        按测试写出的简单 YAML 应用 replacement，让整条链路可以被断言。
        """
        tool = cls(directory, "clang-tidy", exit_code=exit_code,
                   stderr=stderr, fixes_yaml=fixes_yaml)
        tool.apply_tool = cls(
            directory, "clang-apply-replacements", apply_fixes=True,
            exit_code=apply_exit_code, stderr=apply_stderr)
        return tool

    @classmethod
    def make(cls, directory, echo="", exit_code=0):
        """构造假 make/cmake：只记录调用并可选回显。"""
        return cls(directory, "fake-make", exit_code=exit_code,
                   stdout=echo)

    def _install(self):
        script = os.path.join(self.directory, self.name + ".py")
        spec = os.path.join(self.directory, self.name + ".spec.json")
        with io.open(spec, "w", encoding="utf-8") as stream:
            json.dump({
                "calls": self.calls_path,
                "exit_code": self.exit_code,
                "stdout": self.stdout,
                "stderr": self.stderr,
                "sleep": self.sleep,
                "env_name": self.env_name,
                "create_dir": self.create_dir,
                "create_file": self.create_file,
                "create_text": self.create_text,
                "read_stdin": self.read_stdin,
                "echo_stdin": self.echo_stdin,
                "replace": self.replace,
                "fixes_yaml": self.fixes_yaml,
                "fixes_dir": self.fixes_dir,
                "apply_fixes": self.apply_fixes,
            }, stream)
        with io.open(script, "w", encoding="utf-8") as stream:
            stream.write("#!{0}\n".format(sys.executable))
            if self.apply_fixes:
                stream.write(_APPLY_TOOL_SOURCE.replace("@SPEC@", repr(spec)))
            else:
                stream.write(_TOOL_SOURCE.format(spec=spec))
        if os.name == "nt":
            wrapper = os.path.join(self.directory, self.name + ".cmd")
            with io.open(wrapper, "w", encoding="utf-8", newline="") as stream:
                stream.write('@"{0}" "{1}" %*'.format(sys.executable, script))
            os.chmod(script, 0o755) if hasattr(os, "chmod") else None
            return wrapper
        os.chmod(script, 0o755)
        return script


_TOOL_SOURCE = """# -*- coding: utf-8 -*-
import io
import json
import os
import sys
import time

SPEC = json.loads(io.open({spec!r}, encoding="utf-8").read())
with io.open(SPEC["calls"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\\n")
if SPEC.get("env_name"):
    with io.open(SPEC["calls"] + ".env", "a", encoding="utf-8") as stream:
        stream.write(SPEC["env_name"] + "=" + os.environ.get(SPEC["env_name"], "") + "\\n")
if SPEC.get("create_dir"):
    if not os.path.isdir(SPEC["create_dir"]):
        os.makedirs(SPEC["create_dir"])
if SPEC.get("create_file"):
    with io.open(SPEC["create_file"], "w", encoding="utf-8") as stream:
        stream.write(SPEC.get("create_text", ""))
if SPEC.get("sleep"):
    time.sleep(SPEC["sleep"])
data = sys.stdin.read() if SPEC.get("read_stdin") else ""
for pair in SPEC.get("replace") or []:
    data = data.replace(pair[0], pair[1])
if SPEC.get("fixes_yaml"):
    target = None
    for arg in sys.argv[1:]:
        if arg.startswith("--export-fixes="):
            target = arg.split("=", 1)[1]
    if target:
        if SPEC.get("fixes_dir"):
            if not os.path.isdir(target):
                os.makedirs(target)
            target = os.path.join(target, "0.yaml")
        elif os.path.isdir(target):
            target = os.path.join(target, "fixes.yaml")
        with io.open(target, "w", encoding="utf-8") as stream:
            stream.write(SPEC["fixes_yaml"].format(root=SPEC.get("create_dir", "")))
if SPEC.get("stdout"):
    sys.stdout.write(SPEC["stdout"])
if SPEC.get("echo_stdin"):
    sys.stdout.write(data)
if SPEC.get("stderr"):
    sys.stderr.write(SPEC["stderr"])
sys.exit(SPEC.get("exit_code", 0))
"""


_APPLY_TOOL_SOURCE = """# -*- coding: utf-8 -*-
import io
import json
import os
import sys

SPEC = json.loads(io.open(@SPEC@, encoding="utf-8").read())
with io.open(SPEC["calls"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\\n")
if SPEC.get("stderr"):
    sys.stderr.write(SPEC["stderr"])
if SPEC.get("stdout"):
    sys.stdout.write(SPEC["stdout"])
if SPEC.get("exit_code"):
    sys.exit(SPEC.get("exit_code"))


def _scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1].replace("''", "'")
    return text


def _replacements(fix_file):
    items = []
    current = None
    for line in io.open(fix_file, encoding="utf-8"):
        stripped = line.lstrip()
        if stripped.startswith("- FilePath:"):
            current = {"path": _scalar(stripped.split(":", 1)[1])}
            items.append(current)
        elif current is None:
            continue
        elif stripped.startswith("Offset:"):
            current["offset"] = int(stripped.split(":", 1)[1])
        elif stripped.startswith("Length:"):
            current["length"] = int(stripped.split(":", 1)[1])
        elif stripped.startswith("ReplacementText:"):
            current["text"] = _scalar(line.split(":", 1)[1])
    return [item for item in items
            if "offset" in item and "length" in item and "text" in item]


def _apply(items):
    grouped = {}
    for item in items:
        grouped.setdefault(item["path"], []).append(item)
    for path, entries in grouped.items():
        if not os.path.isfile(path):
            continue
        with io.open(path, encoding="utf-8", newline="") as stream:
            text = stream.read()
        for item in sorted(entries, key=lambda entry: entry["offset"],
                           reverse=True):
            start = item["offset"]
            text = text[:start] + item["text"] + text[start + item["length"]:]
        with io.open(path, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)


for name in sorted(os.listdir(sys.argv[1])):
    if name.endswith(".yaml"):
        _apply(_replacements(os.path.join(sys.argv[1], name)))
"""
