#ifndef OS01_CURL_COMPAT_H
#define OS01_CURL_COMPAT_H
#include <errno.h>
#include <sys/select.h>
#ifndef EWOULDBLOCK
#define EWOULDBLOCK EAGAIN
#endif
#ifndef IPPROTO_IP
#define IPPROTO_IP 0
#endif
#endif
