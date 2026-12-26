# mbedTLS recipe build description (invoked by build.py with a private tree).
PKG_NAME := mbedtls
PKG_OUTPUTS := mbedtls-dev mbedtls-host
MBEDTLS_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(MBEDTLS_CONFIG_DIR)/mbedtls-sources.mk

MBEDTLS_COMMON_CFLAGS := \
	-std=gnu11 -O2 -ffreestanding -fno-builtin -fno-stack-protector \
	-fno-asynchronous-unwind-tables -fno-unwind-tables \
	-ffunction-sections -fdata-sections \
	-Wno-unused-parameter -Wno-unused-function -Wno-unused-variable \
	-Wno-implicit-fallthrough -Wno-deprecated-declarations

MBEDTLS_TARGET_CFLAGS := \
	--target=$(TARGET) --sysroot=$(SDK_ROOT) -isystem $(SDK_ROOT)/usr/include \
	$(ARCH_FLAGS) -I$(SRC_DIR)/include -I$(SRC_DIR)/library \
	-I$(OUT_DIR)/config-include \
	-DMBEDTLS_USER_CONFIG_FILE='<mbedtls/os01_mbedtls_config.h>' \
	$(MBEDTLS_COMMON_CFLAGS)

MBEDTLS_HOST_CFLAGS := \
	-I$(SRC_DIR)/include -I$(SRC_DIR)/library \
	-I$(OUT_DIR)/config-include \
	-DMBEDTLS_USER_CONFIG_FILE='<mbedtls/os01_mbedtls_config.h>' \
	$(MBEDTLS_COMMON_CFLAGS)

MBEDTLS_TARGET_OBJS := $(patsubst %.c,$(OUT_DIR)/obj-target/%.o,$(MBEDTLS_SOURCES)) $(OUT_DIR)/obj-target/os01_platform.o
MBEDTLS_HOST_OBJS   := $(patsubst %.c,$(OUT_DIR)/obj-host/%.o,$(MBEDTLS_SOURCES)) $(OUT_DIR)/obj-host/os01_platform.o

$(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h: $(MBEDTLS_CONFIG_DIR)/mbedtls_config.h
	@mkdir -p $(dir $@)
	cp $< $@

$(OUT_DIR)/obj-target/os01_platform.o: $(MBEDTLS_CONFIG_DIR)/os01_platform.c $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h
	@mkdir -p $(dir $@)
	$(CC) $(MBEDTLS_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/os01_platform.o: $(MBEDTLS_CONFIG_DIR)/os01_platform.c $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h
	@mkdir -p $(dir $@)
	$(HOST_CC) $(MBEDTLS_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-target/%.o: $(SRC_DIR)/library/%.c $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h
	@mkdir -p $(dir $@)
	$(CC) $(MBEDTLS_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/%.o: $(SRC_DIR)/library/%.c $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h
	@mkdir -p $(dir $@)
	$(HOST_CC) $(MBEDTLS_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/target/usr/lib/libmbedtls.a: $(MBEDTLS_TARGET_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcs $@ $^

$(OUT_DIR)/host/usr/lib/libmbedtls.a: $(MBEDTLS_HOST_OBJS)
	@mkdir -p $(dir $@)
	$(HOST_AR) rcs $@ $^

mbedtls-dev: $(OUT_DIR)/target/usr/lib/libmbedtls.a $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h
	@mkdir -p $(OUT_DIR)/target/usr/include
	cp -R $(SRC_DIR)/include/mbedtls $(SRC_DIR)/include/psa $(OUT_DIR)/target/usr/include/
	cp $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h $(OUT_DIR)/target/usr/include/mbedtls/os01_mbedtls_config.h

mbedtls-host: $(OUT_DIR)/host/usr/lib/libmbedtls.a $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h
	@mkdir -p $(OUT_DIR)/host/usr/include
	cp -R $(SRC_DIR)/include/mbedtls $(SRC_DIR)/include/psa $(OUT_DIR)/host/usr/include/
	cp $(OUT_DIR)/config-include/mbedtls/os01_mbedtls_config.h $(OUT_DIR)/host/usr/include/mbedtls/os01_mbedtls_config.h
