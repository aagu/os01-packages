/* Static The Silver Searcher (ag) 3.0.0 configuration for OS01. */
#ifndef AG_OS01_CONFIG_H
#define AG_OS01_CONFIG_H

#define PACKAGE "the_silver_searcher"
#define PACKAGE_BUGREPORT "https://github.com/ggreer/the_silver_searcher/issues"
#define PACKAGE_NAME "the_silver_searcher"
#define PACKAGE_STRING "the_silver_searcher 3.0.0"
#define PACKAGE_TARNAME "the_silver_searcher"
#define PACKAGE_URL "https://github.com/ggreer/the_silver_searcher"
#define PACKAGE_VERSION "3.0.0"
#define VERSION "3.0.0"

#define PCRE2_CODE_UNIT_WIDTH 8

/* OS01 libc + ld.so capabilities */
#define HAVE_PTHREAD_H 1
#define HAVE_DIRENT_DTYPE 1
#define HAVE_GETLINE 1
#define HAVE_MEMMEM 1
#define HAVE_REALPATH 1
#define HAVE_STRNDUP 1
#define HAVE_VASPRINTF 1

/* Features intentionally disabled on OS01 */
#undef HAVE_DIRENT_DNAMLEN
#undef HAVE_ERR_H
#undef HAVE_FGETLN
#undef HAVE_FOPENCOOKIE
#undef HAVE_LZMA_H
#undef HAVE_PLEDGE
#undef HAVE_PTHREAD_SETAFFINITY_NP
#undef HAVE_STRLCPY
#undef HAVE_SYS_CPUSET_H
#undef HAVE_ZLIB_H
#undef USE_CPU_SET

#endif /* AG_OS01_CONFIG_H */
