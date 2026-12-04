"""四个工具共享的基础件。

这里只放无业务语义的代码：配置读取（TOML 由标准库 ``tomllib`` 解析）、
平台层（host）、进程执行（process）、路径解析/边界判断、编译数据库读写/
校验/生成（compile_db）、可执行文件查找（tools，底层是 ``shutil.which``）、
C/C++ 词法级文本处理（cpp，屏蔽注释/字面量）、纯文本截断（text）。
两个以上工具共用的配置语义也在这里：``[test]`` 的框架/字段组合
（test_config）与 ``[test_project]`` 的解析（test_project）。工具特有的
配置、错误和执行模型留在各自的包里；
``common`` 不 import 任何工具代码。
"""
