# -*- coding: utf-8 -*-
"""编译数据库损坏后的恢复：用内置原生解析器重新生成并复检。

职责边界：本模块只在 ``validate`` 判定数据库不可信（JSON 不可读或路径/
命令含 latin-1 乱码）后被调用，负责打印损坏提示、按构建系统选择重新生成
路径、并对新数据库做最小复检。生成器本身的实现不在这里，见
:mod:`cxx_tools.standardize.compile_db.generate`；本模块不依赖 ``validate``，
避免与 ``validate -> recover`` 形成环。
"""

from cxx_tools.common.compile_db.database import (database_path,
                                                 inspect_database)

from .generate import (generate_cmake, generate_cmake_test_project,
                       generate_native, generate_qmake)


def print_database_damage_hint(compile_dir):
    """输出"数据库疑似编码损坏，改用原生解析"的明确提示。

    Args:
        compile_dir (str): 损坏数据库所在目录。
    """
    print("[cxx-standardize] compile_commands.json at {0} appears to be "
          "encoding-damaged (latin-1 mojibake in paths/commands); the "
          "database cannot be trusted for tidy".format(compile_dir))
    print("[cxx-standardize] regenerate it with the built-in native parser "
          "(make -n -B output parsed as UTF-8)"
          "（编译数据库疑似编码损坏，请改用原生解析生成）")


def recover_compile_commands(cfg):
    """数据库不可用时用内置原生解析器重新生成。

    原生解析器优先（避免外部工具的非 UTF-8 解码缺陷）；没有 Makefile
    时对 CMake 项目退回重新 configure。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 重新生成且校验通过的数据库目录；失败时 None。
    """
    if not cfg.get("auto_compile_commands", True):
        print("[cxx-standardize] auto_compile_commands is disabled; cannot "
              "regenerate the damaged database automatically")
        return None
    print("[cxx-standardize] falling back to the built-in native parser "
          "(make -n -B output parsed as UTF-8)")
    generated = generate_native(cfg)
    if generated is None:
        # CMake/Ninja 工程可能没有 Makefile，退回对应构建系统的 configure。
        # 测试工程走它自己的构建系统生成器（含多配置数据库查找）。
        if cfg.get("build_system") == "cmake":
            generated = generate_cmake_test_project(cfg)
        elif cfg.get("build_system") == "qmake":
            generated = generate_qmake(cfg)
        else:
            generated = generate_cmake(cfg)
    if generated is None:
        print("[cxx-standardize] native fallback failed; delete or fix the "
              "damaged compile_commands.json and regenerate it")
        return None
    report = inspect_database(database_path(generated))
    if not report.readable or report.encoding_damaged:
        print("[cxx-standardize] regenerated compile_commands.json is still "
              "unusable")
        return None
    return generated
