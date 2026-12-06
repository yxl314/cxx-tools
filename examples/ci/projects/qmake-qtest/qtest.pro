QT += core testlib
QT -= gui

CONFIG += console testcase
CONFIG -= app_bundle

TEMPLATE = app
TARGET = tst_example

HEADERS += tst_example.h
SOURCES += tst_example.cpp

# Windows win32-g++ 默认 debug_and_release：产物会落到 release/ 子目录。
# 示例要求单一产物布局（Linux 无此 CONFIG），两平台共用同一份 ci.toml。
CONFIG -= debug_and_release
