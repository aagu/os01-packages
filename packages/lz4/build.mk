# lz4 recipe build description (invoked by build.py with a private tree).
PKG_NAME := lz4
PKG_OUTPUTS := lz4-dev lz4-host
LZ4_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(LZ4_CONFIG_DIR)/lz4-sources.mk

LZ4_TARGET_CFLAGS := \
	--target=$(TARGET) --sysroot=$(SDK_ROOT) -isystem $(SDK_ROOT)/usr/include \
	-std=gnu11 -O2 -w -ffreestanding -fno-stack-protector \
	-DXXH_NAMESPACE=LZ4_ $(ARCH_FLAGS) -I$(SRC_DIR)/lib
LZ4_HOST_CFLAGS := \
	-std=gnu11 -O2 -w -DXXH_NAMESPACE=LZ4_ -I$(SRC_DIR)/lib

LZ4_TARGET_OBJS := $(patsubst %.c,$(OUT_DIR)/obj-target/%.o,$(LZ4_SOURCES))
LZ4_HOST_OBJS   := $(patsubst %.c,$(OUT_DIR)/obj-host/%.o,$(LZ4_SOURCES))

$(OUT_DIR)/obj-target/%.o: $(SRC_DIR)/lib/%.c
	@mkdir -p $(dir $@)
	$(CC) $(LZ4_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/%.o: $(SRC_DIR)/lib/%.c
	@mkdir -p $(dir $@)
	$(HOST_CC) $(LZ4_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/target/usr/lib/liblz4.a: $(LZ4_TARGET_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcs $@ $^

$(OUT_DIR)/host/usr/lib/liblz4.a: $(LZ4_HOST_OBJS)
	@mkdir -p $(dir $@)
	$(HOST_AR) rcs $@ $^

lz4-dev: $(OUT_DIR)/target/usr/lib/liblz4.a
	@mkdir -p $(OUT_DIR)/target/usr/include/lz4
	for h in $(LZ4_PUBLIC_HEADERS); do cp $(SRC_DIR)/lib/$$h $(OUT_DIR)/target/usr/include/$$h; done
	cp $(SRC_DIR)/lib/lz4.c $(OUT_DIR)/target/usr/include/lz4/lz4.c

lz4-host: $(OUT_DIR)/host/usr/lib/liblz4.a
	@mkdir -p $(OUT_DIR)/host/usr/include/lz4
	for h in $(LZ4_PUBLIC_HEADERS); do cp $(SRC_DIR)/lib/$$h $(OUT_DIR)/host/usr/include/$$h; done
	cp $(SRC_DIR)/lib/lz4.c $(OUT_DIR)/host/usr/include/lz4/lz4.c
