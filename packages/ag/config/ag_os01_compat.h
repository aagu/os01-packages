/* OS01 POSIX compatibility declarations for ag (The Silver Searcher). */
#ifndef AG_OS01_COMPAT_H
#define AG_OS01_COMPAT_H

#include <stdio.h>

#ifndef BUFSIZ
#define BUFSIZ 4096
#endif

static inline void flockfile(FILE *stream) {
    (void)stream;
}

static inline void funlockfile(FILE *stream) {
    (void)stream;
}

FILE *popen(const char *command, const char *mode);
int pclose(FILE *stream);

#endif /* AG_OS01_COMPAT_H */
