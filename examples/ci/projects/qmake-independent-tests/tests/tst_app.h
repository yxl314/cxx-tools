#ifndef TST_APP_H
#define TST_APP_H

#include <QObject>

class TstApp : public QObject
{
    Q_OBJECT

private slots:
    void arithmetic();
};

#endif
