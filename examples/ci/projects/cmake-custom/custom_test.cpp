#include <cstdio>

int main(int argc, char** argv)
{
    if (argc > 1) {
        std::printf("cmake-custom example: ok (%s)\n", argv[1]);
    } else {
        std::printf("cmake-custom example: ok\n");
    }
    return 0;
}
