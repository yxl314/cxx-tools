cmake_minimum_required(VERSION 3.12)
project(ci_example_cmake_gtest LANGUAGES CXX)

find_package(GTest REQUIRED)
find_package(Threads REQUIRED)

include_directories(${GTEST_INCLUDE_DIRS})

add_executable(example_gtest test_main.cpp)
target_link_libraries(example_gtest ${GTEST_BOTH_LIBRARIES} Threads::Threads)
