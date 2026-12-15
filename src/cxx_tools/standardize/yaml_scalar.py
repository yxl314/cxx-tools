# -*- coding: utf-8 -*-
r"""clang-tidy fix YAML 的标量解码（单引号 / 双引号 / 裸值三种形状）。

clang-tidy 的 fix YAML 由 ``llvm::yaml`` 生成，它只在"必须加引号"时才加
引号：裸路径 ``main.cpp``、单引号 ``'main.cpp'``、双引号 ``"main.cpp"``
都可能出现。用哪一种取决于内容——**路径里含非 ASCII 字符（例如中文目录）
时输出的是双引号标量**，只认单引号的解析器会把引号留在路径里，得到
``"/abs/中文/src/a.cpp"`` 这种既不绝对也不存在的路径。standardize 里有
两处解析同一份 YAML（tidy 修复合并与改名导出），必须共用一套解码规则，
否则同一份输入在一条路上正常、另一条路上炸掉。

这里只还原路径与标识符实际会用到的转义：``\\`` 与 ``\"``。其它转义序列
（``\t``、``\uXXXX`` 等）原样保留：命名修复的目标永远是路径或标识符，
真出现这类内容时按"不是当前文件"处理，宁可跳过这条 fix，也不会把源码
路径改错。
"""


def decode_scalar_with_quote(quote, value):
    """按已知引号字符解码 YAML 标量内容。

    Args:
        quote (str): 标量的引号字符（``'`` 或 ``"``）；裸值传空字符串。
        value (str): 去掉外层引号后的标量内容。

    Returns:
        str: 还原转义后的文本。
    """
    if quote == "'":
        return value.replace("''", "'")
    if quote == '"':
        return value.replace("\\\\", "\\").replace('\\"', '"')
    return value


def decode_scalar(value):
    """解码一行 YAML 里冒号后面的标量。

    Args:
        value (str): 原始标量文本（可能带单/双引号，也可能裸值）。

    Returns:
        str: 去引号、还原常见转义后的文本。
    """
    value = value.strip()
    if (len(value) >= 2 and value[0] == value[-1]
            and value[0] in ("'", '"')):
        return decode_scalar_with_quote(value[0], value[1:-1])
    return value
