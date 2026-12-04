# -*- coding: utf-8 -*-
"""打包上下文：一种格式需要知道的全部信息。

格式实现只依赖这个值对象，不依赖 Packager，也不读 Config——"打包一种格式
需要什么"因此是可读的、可单独构造和测试的。
"""


class PackageContext(object):
    """一次打包的全部输入。

    Attributes:
        name (str): 项目名。
        version (str): 版本号。
        stage_root (str): staging 根目录。
        work_dir (str): 本次运行的独占工作目录。
        out_dir (str): 输出目录。
        install_dir (str): 目标机安装目录。
        arch (tuple[str, str, str]): ``(tar, deb, rpm)`` 三套架构标识。
        depends (str): 包元数据中的依赖声明；空表示不声明。
        description (str): 包描述。
        maintainer (str): 包维护者；空值按"未设置"处理，使用 ``unknown``。
        license (str): 许可证标识；空值按"未设置"处理，使用
            ``Proprietary``。目前只有 rpm 的 spec 会写这个字段。
        extra_paths (list[str]): staging 中安装目录之外的额外路径（绝对
            安装路径），供 rpm 的 ``%files`` 一并收录。
        commands (CommandPort): 生成包时执行 dpkg-deb/rpmbuild 的命令端口。
    """

    def __init__(self, name, version, stage_root, work_dir, out_dir,
                 install_dir, arch, depends="", description="",
                 maintainer="unknown", license="Proprietary",
                 extra_paths=None, *, commands):
        """保存一次打包的全部输入。

        Args:
            name (str): 项目名。
            version (str): 版本号。
            stage_root (str): staging 根目录。
            work_dir (str): 本次运行的独占工作目录。
            out_dir (str): 输出目录。
            install_dir (str): 目标机安装目录。
            arch (tuple[str, str, str]): ``(tar, deb, rpm)`` 架构标识。
            depends (str): 依赖声明；空表示不声明。
            description (str): 包描述；空时使用项目名。
            maintainer (str): 包维护者；空时使用 ``unknown``。
            license (str): 许可证标识；空时使用 ``Proprietary``。
            extra_paths (list[str]): 安装目录之外的额外安装路径。
            commands (CommandPort): 生成包时执行外部打包工具的命令端口。
        """
        self.name = name
        self.version = version
        self.stage_root = stage_root
        self.work_dir = work_dir
        self.out_dir = out_dir
        self.install_dir = install_dir
        self.arch = arch
        self.depends = depends
        self.description = description or name
        self.maintainer = maintainer or "unknown"
        self.license = license or "Proprietary"
        self.extra_paths = list(extra_paths or [])
        self.commands = commands
