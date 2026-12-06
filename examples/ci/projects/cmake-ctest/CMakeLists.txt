cmake_minimum_required(VERSION 3.12)
project(ci_example_cmake_ctest LANGUAGES CXX)

enable_testing()

add_executable(example_test test_main.cpp)
add_test(NAME example_test COMMAND example_test)
