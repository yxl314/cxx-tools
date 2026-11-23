#!/bin/sh
set -eu
cmake -S cmake -B build/ci
cmake --build build/ci -- -j"${JOBS:-4}"
