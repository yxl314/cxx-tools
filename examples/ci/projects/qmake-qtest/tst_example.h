#ifndef TST_EXAMPLE_H
#define TST_EXAMPLE_H

#include <QObject>

class TstExample : public QObject
{
    Q_OBJECT

private slots:
    void arithmetic();
};

#endif
