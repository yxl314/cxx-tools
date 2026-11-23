# -*- coding: utf-8 -*-
"""四个工具共用的进程退出码约定。

这些数字来自 shell 惯例（130 是被 Ctrl-C 打断，127 是命令无法启动），不是
随手写的量；两个入口脚本和各自的子进程执行层都从这里取值，避免同一个数字
在多处各写一份、解释也各写一遍。
"""


# 成功。
EXIT_OK = 0

# 执行期失败：检查不通过、构建/测试失败等。
EXIT_FAILURE = 1

# 配置或用法错误：配置键非法、参数冲突、前置条件不满足等。
EXIT_USAGE = 2

# Ctrl-C 打断。CLI 入口捕获 KeyboardInterrupt 后以它退出。
EXIT_INTERRUPTED = 130

# 子进程无法启动（可执行文件不存在等），与 shell 的 "command not found" 一致。
EXIT_COMMAND_MISSING = 127

# 子进程执行超时，与 GNU timeout 的退出码一致；调用方据此区分超时与普通失败。
EXIT_TIMEOUT = 124

# 子进程存在但无法执行（权限不足、格式错误等），与 shell 惯例一致。
EXIT_CANNOT_EXECUTE = 126
