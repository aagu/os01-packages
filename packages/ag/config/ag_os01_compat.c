/* OS01 POSIX popen/pclose compatibility helper for ag (The Silver Searcher). */

#include "ag_os01_compat.h"

#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

#define AG_POPEN_MAX 16

struct popen_entry {
    FILE *stream;
    pid_t pid;
};

static pthread_mutex_t g_popen_mtx = PTHREAD_MUTEX_INITIALIZER;
static struct popen_entry g_popen_table[AG_POPEN_MAX];

FILE *popen(const char *command, const char *mode) {
    int is_read;
    int pfd[2];
    pid_t pid;
    FILE *fp;

    if (!command || !mode || (mode[0] != 'r' && mode[0] != 'w') || mode[1] != '\0') {
        errno = EINVAL;
        return NULL;
    }
    is_read = (mode[0] == 'r');

    if (pipe(pfd) < 0) {
        return NULL;
    }

    pid = fork();
    if (pid < 0) {
        close(pfd[0]);
        close(pfd[1]);
        return NULL;
    }

    if (pid == 0) {
        if (is_read) {
            close(pfd[0]);
            if (pfd[1] != STDOUT_FILENO) {
                dup2(pfd[1], STDOUT_FILENO);
                close(pfd[1]);
            }
        } else {
            close(pfd[1]);
            if (pfd[0] != STDIN_FILENO) {
                dup2(pfd[0], STDIN_FILENO);
                close(pfd[0]);
            }
        }
        execl("/bin/sh", "sh", "-c", command, (char *)NULL);
        _exit(127);
    }

    if (is_read) {
        close(pfd[1]);
        fp = fdopen(pfd[0], "r");
        if (!fp) {
            close(pfd[0]);
            waitpid(pid, NULL, 0);
            return NULL;
        }
    } else {
        close(pfd[0]);
        fp = fdopen(pfd[1], "w");
        if (!fp) {
            close(pfd[1]);
            waitpid(pid, NULL, 0);
            return NULL;
        }
    }

    pthread_mutex_lock(&g_popen_mtx);
    for (int i = 0; i < AG_POPEN_MAX; i++) {
        if (g_popen_table[i].stream == NULL) {
            g_popen_table[i].stream = fp;
            g_popen_table[i].pid = pid;
            pthread_mutex_unlock(&g_popen_mtx);
            return fp;
        }
    }
    pthread_mutex_unlock(&g_popen_mtx);

    fclose(fp);
    waitpid(pid, NULL, 0);
    errno = EMFILE;
    return NULL;
}

int pclose(FILE *stream) {
    pid_t pid = -1;
    int status = 0;

    if (!stream) {
        errno = EINVAL;
        return -1;
    }

    pthread_mutex_lock(&g_popen_mtx);
    for (int i = 0; i < AG_POPEN_MAX; i++) {
        if (g_popen_table[i].stream == stream) {
            pid = g_popen_table[i].pid;
            g_popen_table[i].stream = NULL;
            g_popen_table[i].pid = 0;
            break;
        }
    }
    pthread_mutex_unlock(&g_popen_mtx);

    fclose(stream);
    if (pid <= 0) {
        errno = ECHILD;
        return -1;
    }

    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) {
            return -1;
        }
    }
    return status;
}
