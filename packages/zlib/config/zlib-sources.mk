# config/zlib-sources.mk — Explicit source list for thirdpart/zlib (v1.4).
# Paths are relative to thirdpart/zlib/.

ZLIB_CORE_SOURCES := \
	adler32.c \
	crc32.c \
	deflate.c \
	infback.c \
	inffast.c \
	inflate.c \
	inftrees.c \
	trees.c \
	zutil.c

ZLIB_GZ_SOURCES := \
	compress.c \
	uncompr.c \
	gzclose.c \
	gzlib.c \
	gzread.c \
	gzwrite.c

ZLIB_SOURCES := $(ZLIB_CORE_SOURCES) $(ZLIB_GZ_SOURCES)

ZLIB_PUBLIC_HEADERS := \
	zlib.h \
	zconf.h
