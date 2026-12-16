# -*- coding: utf-8 -*-
"""安装暂存目录管理的内部实现，不属于公开 API。"""

import os
import posixpath
import shutil

from ...common import host
from ..deps.elf import has_dynamic_section, is_elf, is_static_pie
from ..layout import install_path
from ...common.log import log, warn
from ...common.fs import copy_file, copy_tree, find_executables, remove_tree
from ...common.paths import ensure_dir, is_absolute_path, resolve
from ...common.errors import ConfigError
from ..errors import PackError

_EXTRA_LABELS = ("files", "dirs")


def _split_extra_item(item, source_exists):
    """把 ``源:目标`` 文本拆成 ``(源, 目标)``。

    Windows 上源路径可能以盘符（``C:``）开头，盘符冒号不是分隔符：跳过它
    后按**第一个**冒号拆分。这样目标里的盘符/UNC 绝对路径（``data.txt:C:/x``）
    会完整落进目标部分，由 :func:`_parse_extra_item` 报"目标必须相对包根"，
    而不是像"从最后一个冒号拆分"那样把源拼成不存在的 ``data.txt:C``。

    POSIX 的文件名允许冒号：从右往左尝试每个冒号，选第一个"源路径存在"的
    切分点；都不存在时退回第一个冒号，让调用方照旧报出"源不存在"的配置
    错误。

    Args:
        item (str): ``源:目标`` 形式的配置值。
        source_exists (callable): ``源文本 -> bool``，用于判断候选源是否存在。

    Returns:
        tuple[str, str]: ``(源文本, 目标文本)``；不含冒号时调用方提前报错。
    """
    if host.is_windows():
        # 盘符是 item[1] == ":" 且 item[2] 是路径分隔符（C:\ 或 C:/）。
        start = 2 if (len(item) > 2 and item[1] == ":" and
                      item[2] in ("\\", "/") and item[0].isalpha()) else 0
        index = item.find(":", start)
        if index < 0:
            return item, ""
        return item[:index], item[index + 1:]
    index = item.rfind(":")
    while index >= 0:
        source = item[:index]
        if source and source_exists(source):
            return source, item[index + 1:]
        index = item.rfind(":", 0, index)
    return item.split(":", 1)


def _iter_absolute_source_links(source_path):
    """列出 ``package.files``/``package.dirs`` 源树里的绝对符号链接。

    遍历源树但不跟随任何链接（链接本身是载荷的一部分，跟进目标目录可能
    越过源树）；与 ``normalize_links`` 的 ``_iter_symlink_paths`` 同一判定
    （``os.path.islink`` + ``os.readlink`` 是否绝对）。

    Args:
        source_path (str): 源文件或源目录的绝对路径。

    Yields:
        tuple[str, str]: ``(源树内的链接路径, 链接目标)``。
    """
    if os.path.islink(source_path):
        target = os.readlink(source_path)
        if os.path.isabs(target):
            yield source_path, target
        return
    if not os.path.isdir(source_path):
        return
    stack = [source_path]
    while stack:
        directory = stack.pop()
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            path = os.path.join(directory, name)
            if os.path.islink(path):
                target = os.readlink(path)
                if os.path.isabs(target):
                    yield path, target
            elif os.path.isdir(path):
                stack.append(path)


def _reject_absolute_source_links(source_path, label):
    """拒绝 ``package.files``/``package.dirs`` 源树里的绝对符号链接。

    与 staging 的 ``normalize_links`` 同一判定：包必须自足，绝对链接只指向
    构建机路径。复制阶段原本走 ``common.fs`` 的"安装结果"链接策略，绝对
    链接会被解引用成宿主文件实体（``/etc/hostname`` 的内容静默进包），而
    ``normalize_links`` 只检查已经复制进 staging 的链接、看不到这一步。
    因此必须在复制前拒绝；相对链接保留（搬进包后仍按相对路径解析）。

    Args:
        source_path (str): 源文件或源目录的绝对路径。
        label (str): 出错时使用的配置项名称。

    Raises:
        ConfigError: 源树里存在指向绝对路径的符号链接。
    """
    for path, target in _iter_absolute_source_links(source_path):
        raise ConfigError(
            "%s source contains an absolute symbolic link: %s -> %s; "
            "a package must be self-contained: replace it with a real file "
            "or a relative link" % (label, path, target))


def _copy_extra_tree(source, destination):
    """复制 ``package.dirs`` 源目录，保留相对符号链接。

    staging 里的链接契约由 ``normalize_links`` 统一（相对链接原样保留），
    源目录复制是同一契约的另一个入口，不能在复制阶段把相对链接解引用。
    ``common.fs.copy_tree`` 的策略是为"安装结果"设计的（文件链接一律跟随），
    所以这里用 ``copytree(symlinks=True)``。绝对链接已由
    :func:`_reject_absolute_source_links` 在解析阶段拒绝。

    Args:
        source (str): 源目录。
        destination (str): staging 内的目标目录。

    Raises:
        OSError: 复制失败。
    """
    try:
        shutil.copytree(source, destination, symlinks=True,
                        dirs_exist_ok=True)
    except OSError:
        if not host.is_windows():
            raise
        # Windows 创建符号链接需要管理员权限或开发者模式：退回安装结果的
        # 复制策略（解引用相对链接，带链接环保护）。绝对链接此前已拒绝。
        copy_tree(source, destination)


def _parse_extra_item(config, item, label):
    """解析一条 ``源:目标`` 额外文件/目录配置。

    Args:
        config (Config): 项目配置。
        item (str): ``源:目标`` 形式的配置值。
        label (str): 出错时使用的配置项名称。

    Returns:
        tuple[str, str]: 源绝对路径和目标路径（后者仍是安装路径）。

    Raises:
        ConfigError: 缺少冒号、源文件不存在、目标为空/绝对，目标含 ``..``
            而逃出 staging 根目录，或源树里存在绝对符号链接。
    """
    if ":" not in item:
        raise ConfigError("%s must be src:dest: %s" % (label, item))
    source, destination = _split_extra_item(
        item, lambda value: os.path.exists(resolve(config.root, value)))
    if not source:
        # 空源会被 resolve(root, "") 解析成项目根：staging 在项目根内时
        # 报出的是"源包含 staging"，在项目根之外时更会把整个项目树静默
        # 复制进包。笔误必须按配置错误报出。
        raise ConfigError(
            "%s source must not be empty: %r" % (label, item))
    if host.is_windows():
        # 目标里的反斜杠统一成 / 便于校验。
        destination = destination.replace("\\", "/")
    if host.is_windows() and is_absolute_path(destination):
        # Windows 包是自包含 staging：目标必须相对包根。盘符/UNC/根分隔符
        # 开头的目标不能被静默改写成包内相对路径（UNC 会丢前缀）——那是
        # 布局与用户配置毫不相干的产物。
        raise ConfigError(
            "%s destination must be relative to the package root: %s"
            % (label, destination))
    parts = [part for part in destination.split("/")
             if part not in ("", ".")]
    if not parts:
        raise ConfigError("%s destination must not be empty: %s" % (
            label, item))
    if ".." in parts:
        raise ConfigError("%s destination escapes staging root: %s" % (
            label, destination))
    source_path = resolve(config.root, source)
    if not os.path.exists(source_path):
        raise ConfigError("%s source not found: %s" % (label, source_path))
    _reject_absolute_source_links(source_path, label)
    return source_path, destination


def validate_extra(config):
    """校验 ``package.files`` / ``package.dirs`` 的源路径。

    预检与真正复制共用同一份解析规则，不会出现预检放行、复制时才报错。

    Args:
        config (Config): 项目配置。

    Raises:
        ConfigError: 配置格式错误或源文件不存在。
    """
    for name in _EXTRA_LABELS:
        label = "package." + name
        for item in config.get_list("package", name):
            _parse_extra_item(config, item, label)


class Stager(object):
    """管理 ``<out>/.cxx_pkg-work/stage`` 下的安装目录树。

    Args:
        root (str): staging 根目录。
        install_dir (str): 应用在目标系统中的安装目录。
        commands (CommandPort): 执行 patchelf 的命令端口。
    """

    def __init__(self, root, install_dir, *, commands):
        """初始化暂存目录管理器。

        Args:
            root (str): staging 根目录。
            install_dir (str): 应用安装目录。
            commands (CommandPort): 执行 patchelf 的命令端口。

        Raises:
            ConfigError: 安装目录解析后逃出 staging 根目录。
        """
        self.root = root
        self.install_dir = install_dir
        self._commands = commands
        if host.is_windows() and install_dir in ("", ".", "./"):
            # Windows 包是自包含目录：空 install_dir 表示 staging 根目录。
            self.app_dir = root
        else:
            self.app_dir = os.path.join(root, install_dir.lstrip("/"))
        # 兜底：无论 install_dir 怎么写，应用目录都必须落在 stage_root 之内。
        # 上一层的配置校验已经在源头拦住 ../，这里再核一次是为了防住"以后有人
        # 从别的入口构造 Stager"——打出一个不含应用的空包是最难查的失败。
        resolved_root = os.path.realpath(root)
        resolved_app = os.path.realpath(self.app_dir)
        if (resolved_app != resolved_root and
                not resolved_app.startswith(resolved_root + os.sep)):
            raise ConfigError(
                "install_dir escapes the staging root: %s" % install_dir)
        self.lib_dir = os.path.join(self.app_dir, "lib")
        self.plugin_dir = os.path.join(self.app_dir, "plugins")
        self.app_path = ""
        # 安装目录之外的额外路径（[package] files/dirs 的目标）。rpm 的
        # %files 也必须收录它们，否则 tar/deb 里有、rpm 里没有。
        self.extra_paths = []

    def prepare(self):
        """在构建前清理并重建 staging 目录。"""
        remove_tree(self.root)
        ensure_dir(self.app_dir)

    def _candidate_names(self, preferred_names):
        """展开候选可执行文件名。

        Windows 上目标名通常不带扩展名，而实际产物是 ``<target>.exe``；
        这里统一补出两种写法，供直接候选与按名查找共用。

        Args:
            preferred_names (list[str]): 配置给出的候选名。

        Returns:
            list[str]: 去重后的候选文件名（含 Windows 的 .exe 形式）。
        """
        names = []
        for name in preferred_names:
            if not name:
                continue
            if name not in names:
                names.append(name)
            if host.is_windows() and not name.lower().endswith(".exe"):
                suffixed = name + ".exe"
                if suffixed not in names:
                    names.append(suffixed)
        return names

    def locate_app(self, preferred_names):
        """查找已安装的可执行文件并记录其路径。

        安装规则可以把可执行文件放在 ``install_dir`` 内任意位置（例如 CMake 的
        ``RUNTIME DESTINATION bin``），也可以放到 ``install_dir`` 之外（例如
        qmake 的绝对 ``target.path = /usr/bin`` 或 ``/usr/local/bin``）。
        前者按目录递归查找；后者没有固定目录可猜，按配置的目标名在整个 staging
        中查找。

        Args:
            preferred_names (list[str]): 优先尝试的可执行文件名。

        Returns:
            str: 找到的可执行文件路径。

        Raises:
            PackError: 暂存目录中找不到可执行文件。
        """
        names = self._candidate_names(preferred_names)
        candidates = []
        for name in names:
            candidates.extend([
                os.path.join(self.app_dir, name),
                os.path.join(self.app_dir, "bin", name),
            ])
        for candidate in candidates:
            if os.path.isfile(candidate):
                self.app_path = candidate
                return candidate
        # 按目标名查找：qmake 的绝对 target.path 会把可执行文件装到 install_dir
        # 之外（/usr/bin、/usr/local/bin 等），那里没有固定子目录可枚举。
        staged = find_executables(self.root)
        for name in names:
            for path in staged:
                if os.path.basename(path) == name:
                    self.app_path = path
                    return path
        # 不用“staging 里唯一的可执行文件”兜底：target 名字不匹配时
        # 静默打包另一个程序，产物看起来成功但装错程序。
        raise PackError(
            "no installed executable named %s found in staging; "
            "qmake projects need target.path/INSTALLS, "
            "CMake projects need install(TARGETS ...)"
            % (", ".join(names) or "(unnamed)"))

    def copy_extra(self, config):
        """复制用户配置的额外文件和目录到 stage。

        Args:
            config (Config): 项目配置。

        Raises:
            ConfigError: 复制项格式错误、源文件不存在，或源树含绝对符号链接。
            PackError: 目标逃出 staging 根目录，或复制失败。
        """
        for item in config.get_list("package", "files"):
            self._copy_item(config, item, "package.files")
        for item in config.get_list("package", "dirs"):
            self._copy_item(config, item, "package.dirs")

    def _copy_item(self, config, item, label):
        """复制一条 ``源:目标`` 配置项。

        Args:
            config (Config): 项目配置。
            item (str): ``源:目标`` 形式的配置值。
            label (str): 出错时使用的配置项名称。

        Raises:
            ConfigError: 配置格式错误、源文件不存在、源树含绝对符号链接，
                或源/目标与 staging 存在包含关系（复制会自我递归）。
            PackError: 目标路径逃出 staging 根目录，或复制失败。
        """
        source_path, destination = _parse_extra_item(config, item, label)
        target = os.path.join(self.root, destination.lstrip("/"))
        root_real = os.path.realpath(self.root)
        target_real = os.path.realpath(target)
        if (target_real != root_real and
                not target_real.startswith(root_real + os.sep)):
            raise PackError("%s destination escapes staging root: %s" % (
                label, destination))
        self._reject_recursive_copy(source_path, destination, label)
        if os.path.isdir(source_path):
            _copy_extra_tree(source_path, target)
        else:
            if destination.endswith("/"):
                target = os.path.join(target, os.path.basename(source_path))
            copy_file(source_path, target)
        installed = install_path(self.root, target)
        if installed not in self.extra_paths:
            self.extra_paths.append(installed)

    def _reject_recursive_copy(self, source_path, destination, label):
        """拒绝会把 staging 复制进自身的 ``package.files``/``package.dirs``。

        典型触发：``dirs = [".:copied"]`` 以项目根为源，而 staging 位于
        ``<out_dir>/.cxx_pkg-work-<run>/stage``——源树包含 staging（以及
        out_dir），``copy_tree`` 会把目标目录连同自身一路复制下去，直到
        路径长度超限，报出一个嵌套数百层、几乎无法阅读的文件系统错误，
        且已经写坏大量目录。命中包含关系时在复制前按配置错误报出。

        只要 staging 根目录（本次运行的临时目录）与源路径存在包含关系就
        拦截；out_dir 包含 staging，因此"源包含 out_dir"同样会被拦下。

        Args:
            source_path (str): 解析后的源绝对路径。
            destination (str): staging 内的目标安装路径（用于错误信息）。
            label (str): 出错时使用的配置项名称。

        Raises:
            ConfigError: 源在 staging 内、staging 在源内，或目录目标位于
                源树内。
        """
        root_real = os.path.realpath(self.root)
        source_real = os.path.realpath(source_path)
        target_real = os.path.realpath(
            os.path.join(self.root, destination.lstrip("/")))
        if source_real == root_real or source_real.startswith(root_real + os.sep):
            raise ConfigError(
                "%s source is inside the staging directory: %s"
                % (label, source_path))
        if root_real.startswith(source_real + os.sep):
            raise ConfigError(
                "%s source contains the staging directory (or the output "
                "directory); refusing to copy it into itself: %s"
                % (label, source_path))
        if (os.path.isdir(source_path) and
                (target_real == source_real or
                 target_real.startswith(source_real + os.sep))):
            raise ConfigError(
                "%s destination is inside its source directory: %s"
                % (label, destination))

    def fix_rpath(self):
        """重写 RPATH，使移动后的包能找到自带动态库。

        patchelf 固定从 PATH 里按 ``patchelf`` 名探测；没有其它来源。

        Raises:
            PackError: 未找到可执行文件，或 patchelf 处理失败。
            ConfigError: 需要 patchelf 但机器上没有安装。
        """
        if host.is_windows():
            # PE 二进制没有 RPATH；DLL 由 Windows 加载器按 exe 目录搜索。
            log("RPATH: skipped on Windows")
            return
        if not self.app_path:
            raise PackError("cannot fix RPATH before locating the executable")
        patchelf = shutil.which("patchelf")
        if not patchelf:
            if self._bundles_elf():
                raise ConfigError(
                    "patchelf is required to package bundled ELF files")
            warn("patchelf not found; no bundled ELF files need RPATH")
            return
        self._rewrite_rpaths(patchelf)

    def _bundles_elf(self):
        """返回 staging 中主程序之外是否还有需要 RPATH 的动态 ELF。

        缺 patchelf 时用它决定"可以跳过"还是报配置错误。只检查 lib/ 与
        plugins/ 会漏掉 ``package.files``/``package.dirs`` 带进包、安装在
        安装目录之外的辅助 ELF；漏掉时工具会打印"没有需要 RPATH 的 ELF"并
        产出 RPATH 指向构建机路径的包。

        静态 ELF 没有 ``.dynamic``，不需要也写不了 RPATH；主程序由调用方
        单独判断，两者都不计入。

        Returns:
            bool: 存在主程序之外的动态 ELF 时返回 True。
        """
        for base, _dirs, files in os.walk(self.root):
            for name in files:
                path = os.path.join(base, name)
                if path == self.app_path or not os.path.isfile(path):
                    continue
                if (is_elf(path) and has_dynamic_section(path)
                        and not is_static_pie(path)):
                    return True
        return False

    def _rewrite_rpaths(self, patchelf):
        """给暂存目录里所有 ELF 重写 RPATH。

        遍历 app 目录：凡是带动态段的 ELF 都按它到 lib 的相对位置写
        $ORIGIN 形式的 RPATH，lib 下的库写 $ORIGIN，插件目录下的 .so 按
        各自所在目录计算。整个安装目录因此自足，不依赖构建机上的绝对路径。

        判定用 ELF 结构与动态段，不用可执行位：``copy2`` 与 CMake 的
        ``install(FILES)`` 会保留 0644，共享库、插件和 ``package.files``/
        ``package.dirs`` 带进来的动态 ELF 通常没有可执行位；按位过滤会让
        它们保留构建机 RPATH，与依赖收集阶段（依赖闭包会处理这些 ELF）的
        口径不一致。

        主程序先单独处理并校验：配置里的 binary 可能指向脚本或 wrapper（Qt 的
        启动器就是 shell 脚本），那不是 ELF，patchelf 会以 "command failed"
        报错，而真正的原因是"你给的不是二进制"。

        Args:
            patchelf (str): patchelf 命令路径。

        Raises:
            PackError: 主程序不是 ELF（无法重写 RPATH）。
        """
        app_dir = os.path.dirname(self.app_path)
        if not is_elf(self.app_path):
            raise PackError(
                "executable is not an ELF file; cannot set RPATH: %s"
                % self.app_path)
        static_pie = is_static_pie(self.app_path)
        if has_dynamic_section(self.app_path) and not static_pie:
            self._set_rpath(patchelf, self.app_path,
                            self._origin_rpath(os.path.dirname(self.app_path)))
        elif static_pie:
            # 静态 PIE 的 PT_DYNAMIC 只用于自重定位，没有 PT_INTERP，不会加载
            # 动态库；patchelf --set-rpath 会改坏它（实测打包成功但运行段
            # 错误）。这里跳过；若还带了库，下面的检查会报出包必坏。
            log("RPATH: main executable is a static PIE; skipping patchelf "
                "(no dynamic loader): %s" % self.app_path)
            if os.path.isdir(self.lib_dir) and os.listdir(self.lib_dir):
                raise PackError(
                    "executable is a static PIE but the package bundles "
                    "libraries; it cannot load them: %s" % self.app_path)
        elif os.path.isdir(self.lib_dir) and os.listdir(self.lib_dir):
            # 静态主程序 + 自带库：包里带着库却没人会去加载，包出来是坏的
            raise PackError(
                "executable is statically linked but the package bundles "
                "libraries; it cannot use them: %s" % self.app_path)
        # 三个目录的真实路径在下面两轮遍历里都要用：只解析一次，避免轮流
        # 重新 realpath 时改了一处忘了另一处。
        app_root = os.path.realpath(app_dir)
        plugin_root = os.path.realpath(self.plugin_dir)
        lib_root = os.path.realpath(self.lib_dir)
        for base, dirs, files in os.walk(app_dir):
            real_base = os.path.realpath(base)
            if real_base == plugin_root or real_base.startswith(plugin_root + os.sep):
                continue        # 插件由下面的循环统一处理，别打两次
            for name in files:
                path = os.path.join(base, name)
                if path == self.app_path:
                    continue
                if not is_elf(path):
                    continue
                if real_base == lib_root:
                    continue        # 库自身的 RPATH 由下面单独处理
                if not has_dynamic_section(path):
                    # 静态链接的辅助程序没有 .dynamic，patchelf 会失败
                    continue
                if is_static_pie(path):
                    # 静态 PIE 辅助程序也不能被 patchelf 改写
                    continue
                self._set_rpath(patchelf, path, self._origin_rpath(base))
        if os.path.isdir(self.lib_dir):
            for name in os.listdir(self.lib_dir):
                path = os.path.join(self.lib_dir, name)
                if os.path.isfile(path) and is_elf(path):
                    if is_static_pie(path):
                        continue
                    self._set_rpath(patchelf, path, "$ORIGIN")
        if os.path.isdir(self.plugin_dir):
            for base, dirs, files in os.walk(self.plugin_dir):
                for name in files:
                    path = os.path.join(base, name)
                    if name.endswith(".so") and is_elf(path):
                        if is_static_pie(path):
                            continue
                        self._set_rpath(patchelf, path,
                                        self._origin_rpath(base))
        # 安装目录之外的额外 ELF（package.files/dirs）也要能找自带库；
        # 它们不在上面任何固定目录里。同样按动态段判定，不看可执行位：
        # install(FILES) 带进来的 0644 动态 ELF 也需要 RPATH。
        for base, dirs, files in os.walk(self.root):
            real_base = os.path.realpath(base)
            if (real_base == app_root
                    or real_base.startswith(app_root + os.sep)
                    or real_base == plugin_root
                    or real_base.startswith(plugin_root + os.sep)
                    or real_base == lib_root
                    or real_base.startswith(lib_root + os.sep)):
                continue
            for name in files:
                path = os.path.join(base, name)
                if (os.path.isfile(path) and is_elf(path)
                        and has_dynamic_section(path)):
                    if is_static_pie(path):
                        continue
                    self._set_rpath(patchelf, path, self._origin_rpath(base))

    def _origin_rpath(self, object_dir):
        """计算从对象目录到 lib 目录的 $ORIGIN RPATH。

        Args:
            object_dir (str): 可执行文件或插件所在目录。

        Returns:
            str: 形如 ``$ORIGIN/../lib`` 的 RPATH。
        """
        relative = os.path.relpath(self.lib_dir, object_dir)
        if relative == ".":
            return "$ORIGIN"
        return "$ORIGIN/" + relative.replace(os.sep, "/")

    def _set_rpath(self, patchelf, path, value):
        """设置一个文件的 RPATH，失败时立即报错。

        Args:
            patchelf (str): patchelf 命令路径。
            path (str): 待处理的 ELF 文件。
            value (str): 新的 RPATH。

        Raises:
            PackError: patchelf 执行失败。
        """
        self._commands.run([patchelf, "--set-rpath", value, path], check=True)

    def normalize_links(self):
        """把构建/安装规则带进 staging 的绝对符号链接归一。

        ``install(...)``/``cp -a`` 等安装规则可能把指向构建机路径的绝对符号
        链接原样装进 staging。tar/zip/rpm 会把这个绝对路径写进包（目标机上
        悬空，还把构建机路径泄漏进产物）；deb 走 ``copy_file`` 的"绝对链接
        解引用"策略，会把构建机文件内容静默打进包。两种后果都破坏"包内容与
        格式无关且自足"，所以在 RPATH 之后、写包之前统一归一一次。

        规则：

        - 相对链接：原样保留（链接目标随安装树一起搬走，语义不变）。
        - 绝对链接指向目标机安装树内（``[package] install_dir`` 前缀）：改写
          为等价相对链接——这是合法的目标机绝对路径，保留链接语义且不泄漏
          构建机路径。
        - 绝对链接指向 staging 内的构建机路径（安装规则按 staging 真实路径
          建链）：按构建机真实路径改写成相对链接。
        - 其余绝对链接（指向安装树之外的构建机路径，或悬空）：按错误拒绝。
          这类链接在目标机上没有确定含义：保留会泄漏构建机路径，解引用会把
          构建机数据静默打进包。

        Raises:
            PackError: staging 里存在无法归一（安装树之外或悬空）的绝对链接。
        """
        root = os.path.realpath(self.root)
        for path in self._iter_symlink_paths():
            target = os.readlink(path)
            if not os.path.isabs(target):
                continue
            relative = self._relative_link_target(path, target, root)
            if relative is None:
                raise PackError(
                    "staging contains an absolute symbolic link produced by "
                    "the build/install rules: %s -> %s; a package must be "
                    "self-contained: link to a target inside the install tree "
                    "(%s), or install a real file / relative link instead"
                    % (self._display_path(path), target,
                       self.install_dir or "the package root"))
            # Windows 上符号链接的「文件/目录」类型在创建时固定：目录链接
            # 不带 target_is_directory 建出来是文件链接，os.path.isdir 返回
            # False、按目录访问报"目录名无效"。POSIX 忽略该参数，统一传。
            is_directory = os.path.isdir(
                os.path.join(os.path.dirname(path), relative))
            os.unlink(path)
            os.symlink(relative, path, target_is_directory=is_directory)
            log("staging: absolute symlink rewritten as relative: %s -> %s"
                % (self._display_path(path), relative))

    def _iter_symlink_paths(self):
        """深度优先列出 staging 里的全部符号链接（不跟随链接）。

        Yields:
            str: 符号链接路径。
        """
        stack = [self.root]
        while stack:
            directory = stack.pop()
            try:
                names = sorted(os.listdir(directory))
            except OSError:
                continue
            for name in names:
                path = os.path.join(directory, name)
                if os.path.islink(path):
                    yield path
                elif os.path.isdir(path):
                    stack.append(path)

    def _display_path(self, path):
        """把 staging 路径转成包内安装路径（用于日志/错误信息）。

        Args:
            path (str): staging 内的路径。

        Returns:
            str: 以 ``/`` 开头的安装路径。
        """
        try:
            return install_path(self.root, path)
        except ValueError:
            return path

    def _relative_link_target(self, path, target, root):
        """计算绝对符号链接归一后的相对目标。

        Args:
            path (str): 符号链接路径。
            target (str): ``os.readlink`` 读到的绝对目标。
            root (str): staging 根的 ``realpath``。

        Returns:
            str | None: 相对目标；无法归一时返回 None。
        """
        if host.is_windows():
            # Windows 没有"目标机安装树绝对路径"语义：只接受能在 staging
            # 内解析的链接，其余拒绝。
            resolved = self._resolved_inside_staging(path, root)
            if resolved is None:
                return None
            return os.path.relpath(
                resolved, os.path.dirname(path)).replace(os.sep, "/")
        install_dir = self.install_dir or "/"
        if (install_dir == "/" or target == install_dir
                or target.startswith(install_dir + "/")):
            # 目标机安装树内的绝对路径：按安装路径换算相对目标。
            link_install = install_path(self.root, path)
            target_install = posixpath.normpath(target)
            if (install_dir != "/" and target_install != install_dir
                    and not target_install.startswith(install_dir + "/")):
                # normpath 之后跳出了安装树（含 ..）：按无法归一处理。目标
                # 恰好是安装目录根自身时 normpath 不会跳出安装树，仍是合法的
                # 目标机绝对路径。
                return None
            return posixpath.relpath(
                target_install, posixpath.dirname(link_install))
        resolved = self._resolved_inside_staging(path, root)
        if resolved is None:
            return None
        return os.path.relpath(
            resolved, os.path.dirname(path)).replace(os.sep, "/")

    @staticmethod
    def _resolved_inside_staging(path, root):
        """返回符号链接在 staging 内解析出的真实路径。

        Args:
            path (str): 符号链接路径。
            root (str): staging 根的 ``realpath``。

        Returns:
            str | None: 存在且位于 staging 内的真实路径；否则 None。
        """
        try:
            resolved = os.path.realpath(path)
        except OSError:
            return None
        if not os.path.exists(resolved):
            return None
        if resolved == root or resolved.startswith(root + os.sep):
            return resolved
        return None
