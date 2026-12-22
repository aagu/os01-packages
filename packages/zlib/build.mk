# zlib recipe build description (invoked by build.py with a private tree).
PKG_NAME := zlib
PKG_OUTPUTS := zlib-dev zlib-host
ZLIB_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(ZLIB_CONFIG_DIR)/zlib-sources.mk

ZLIB_GEN_ZCONF := $(OUT_DIR)/gen-include/zconf.h

ZLIB_COMMON_DEFS := \
	-DHAVE_UNISTD_H=1 \
	-DHAVE_STDARG_H=1 \
	-DHAVE_VSNPRINTF=1 \
	-DHAVE_HIDDEN=1

ZLIB_TARGET_CFLAGS := \
	--target=$(TARGET) --sysroot=$(SDK_ROOT) -isystem $(SDK_ROOT)/usr/include \
	-std=gnu11 -O2 -w -ffreestanding -fno-stack-protector \
	$(ZLIB_COMMON_DEFS) $(ARCH_FLAGS) \
	-I$(OUT_DIR)/gen-include -I$(SRC_DIR)

ZLIB_HOST_CFLAGS := \
	-std=gnu11 -O2 -w $(ZLIB_COMMON_DEFS) \
	-I$(OUT_DIR)/gen-include -I$(SRC_DIR)

ZLIB_TARGET_OBJS := $(patsubst %.c,$(OUT_DIR)/obj-target/%.o,$(ZLIB_SOURCES))
ZLIB_HOST_OBJS   := $(patsubst %.c,$(OUT_DIR)/obj-host/%.o,$(ZLIB_SOURCES))

$(ZLIB_GEN_ZCONF): $(SRC_DIR)/zconf.h
	@mkdir -p $(dir $@)
	sed -e '/^#if HAVE_UNISTD_H-0.* may be/s/ HAVE_UNISTD_H-0\(.*\) may be/ 1\1 was/' \
	    -e '/^#if HAVE_STDARG_H-0.* may be/s/ HAVE_STDARG_H-0\(.*\) may be/ 1\1 was/' \
	    $< > $@

# OS01's libc declares lseek() in <sys/stat.h> rather than <unistd.h>.
$(OUT_DIR)/obj-target/gzlib.o: ZLIB_TARGET_CFLAGS += -include sys/stat.h

$(OUT_DIR)/obj-target/%.o: $(SRC_DIR)/%.c $(ZLIB_GEN_ZCONF)
	@mkdir -p $(dir $@)
	$(CC) $(ZLIB_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/%.o: $(SRC_DIR)/%.c $(ZLIB_GEN_ZCONF)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(ZLIB_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/target/usr/lib/libz.a: $(ZLIB_TARGET_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcs $@ $^

$(OUT_DIR)/host/usr/lib/libz.a: $(ZLIB_HOST_OBJS)
	@mkdir -p $(dir $@)
	$(HOST_AR) rcs $@ $^

zlib-dev: $(OUT_DIR)/target/usr/lib/libz.a $(ZLIB_GEN_ZCONF)
	@mkdir -p $(OUT_DIR)/target/usr/include
	cp $(SRC_DIR)/zlib.h $(OUT_DIR)/target/usr/include/zlib.h
	cp $(ZLIB_GEN_ZCONF) $(OUT_DIR)/target/usr/include/zconf.h

zlib-host: $(OUT_DIR)/host/usr/lib/libz.a $(ZLIB_GEN_ZCONF)
	@mkdir -p $(OUT_DIR)/host/usr/include
	cp $(SRC_DIR)/zlib.h $(OUT_DIR)/host/usr/include/zlib.h
	cp $(ZLIB_GEN_ZCONF) $(OUT_DIR)/host/usr/include/zconf.h
