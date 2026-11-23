#include "tst_app.h"

#include <QtTest>

void TstApp::arithmetic()
{
    QCOMPARE(2 + 2, 4);
}

QTEST_GUILESS_MAIN(TstApp)
