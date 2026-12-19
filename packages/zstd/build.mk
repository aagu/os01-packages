# zstd recipe build description (invoked by build.py with a private tree).
PKG_NAME := zstd
PKG_OUTPUTS := zstd-dev zstd-host
ZSTD_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(ZSTD_CONFIG_DIR)/zstd-sources.mk

ZSTD_ALL_SRCS := $(ZSTD_COMMON_SOURCES) $(ZSTD_COMPRESS_SOURCES) $(ZSTD_DECOMPRESS_SOURCES)
ZSTD_TARGET_CFLAGS := \
	--target=$(TARGET) --sysroot=$(SDK_ROOT) -isystem $(SDK_ROOT)/usr/include \
	-std=gnu11 -O2 -w -ffreestanding -fno-stack-protector \
	-DZSTD_DISABLE_ASM=1 -DZSTD_LEGACY_SUPPORT=0 $(ARCH_FLAGS) \
	-I$(SRC_DIR)/lib -I$(SRC_DIR)/lib/common
ZSTD_HOST_CFLAGS := \
	-std=gnu11 -O2 -w -DZSTD_DISABLE_ASM=1 -DZSTD_LEGACY_SUPPORT=0 \
	-I$(SRC_DIR)/lib -I$(SRC_DIR)/lib/common

ZSTD_TARGET_OBJS := $(patsubst %.c,$(OUT_DIR)/obj-target/%.o,$(ZSTD_ALL_SRCS))
ZSTD_HOST_OBJS   := $(patsubst %.c,$(OUT_DIR)/obj-host/%.o,$(ZSTD_ALL_SRCS))

$(OUT_DIR)/obj-target/%.o: $(SRC_DIR)/lib/%.c
	@mkdir -p $(dir $@)
	$(CC) $(ZSTD_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/%.o: $(SRC_DIR)/lib/%.c
	@mkdir -p $(dir $@)
	$(HOST_CC) $(ZSTD_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/target/usr/lib/libzstd.a: $(ZSTD_TARGET_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcs $@ $^

$(OUT_DIR)/host/usr/lib/libzstd.a: $(ZSTD_HOST_OBJS)
	@mkdir -p $(dir $@)
	$(HOST_AR) rcs $@ $^

zstd-dev: $(OUT_DIR)/target/usr/lib/libzstd.a
	@mkdir -p $(OUT_DIR)/target/usr/include
	for h in $(ZSTD_PUBLIC_HEADERS); do cp $(SRC_DIR)/lib/$$h $(OUT_DIR)/target/usr/include/$$h; done

zstd-host: $(OUT_DIR)/host/usr/lib/libzstd.a
	@mkdir -p $(OUT_DIR)/host/usr/include
	for h in $(ZSTD_PUBLIC_HEADERS); do cp $(SRC_DIR)/lib/$$h $(OUT_DIR)/host/usr/include/$$h; done
