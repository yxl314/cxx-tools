# Windows 支持

## 行为差异

- 标准输出/错误重定向时切到 UTF-8（errors=replace），中文提示不会因本机代码页
  编码不了而抛错。
- clang-tidy 默认按 MSVC 目标解析；数据库编译器确认为 MinGW/GCC 时追加
  `--extra-arg=--target=<triple>`（i686/i386 → i686，其余 x86_64），能从
  MinGW 工具链路径推导根目录时再追加 `--gcc-toolchain`；编译器未知或无法
  识别时不追加，`cl` 数据库或 `tidy_extra_args` 已含 `--target` 时也不追加。
- 编译数据库清洗、原生解析回退与 POSIX 使用同一套逻辑；`make -n` 输出按
  Windows 命令行规则拆分引号与反斜杠路径。
- `.cmd`/`.bat` 包装器用显式 `cmd.exe /c` 执行：入口路径统一反斜杠，
  参数逐个加引号，`--header-filter=^(A|B)$` 这类含 `|`/括号的正则不会被
  cmd 当成管道；配置 JSON 里的引号与反斜杠按 Windows 规则转义。
- 超时的外部命令扩展以独立进程组启动，用 `taskkill /T /F` 清理进程树。
- 配置文件按 UTF-8 读取，允许 BOM。

## 限制

- 自定义 POSIX shell 脚本需自行提供 shell，或改用 argv 形式的扩展命令。
- 源文件带**只读属性**时 `--apply`/`--rename --apply` 仍能写回：Windows 不
  允许 `os.replace` 直接覆盖只读文件，工具会在替换前先清掉目标文件的只读位
  （写回后文件仍保留原权限位）。失败路径残留的临时文件也会先去掉只读位再删。
  POSIX 上只读位本来就不阻止替换。
- 行尾归一由 format 步骤（clang-format）完成，与 `header_steps` 开关无关：
  混合行尾文件按**首行**行尾归一（首行 LF → 全文 LF，首行 CRLF → 全文
  CRLF），纯 CR 文件按 CRLF 处理；纯 LF 或纯 CRLF 文件保持原行尾。tidy
  插入的多行文本跟随源文件行尾，CRLF 文件不会出现裸 LF 行。
