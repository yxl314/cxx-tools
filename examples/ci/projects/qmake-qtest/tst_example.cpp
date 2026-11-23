#include "tst_example.h"

#include <QtTest>

void TstExample::arithmetic()
{
    QCOMPARE(2 + 2, 4);
}

QTEST_GUILESS_MAIN(TstExample)
