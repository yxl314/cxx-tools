QT -= core gui

CONFIG += console
CONFIG -= app_bundle

TEMPLATE = app
TARGET = custom-test
SOURCES += test_main.cpp

# Windows win32-g++ 默认 debug_and_release：产物会落到 release/ 子目录。
# 示例要求单一产物布局（Linux 无此 CONFIG），两平台共用同一份 ci.toml。
CONFIG -= debug_and_release
