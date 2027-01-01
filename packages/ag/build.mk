# ag (The Silver Searcher) recipe build description (invoked by build.py with a private tree).
# Required variables: SDK_ROOT, DEPS_ROOT, SRC_DIR (patched upstream src/ dir),
# OUT_DIR, CC, TARGET, ARCH_FLAGS.
PKG_NAME := ag
PKG_OUTPUTS := ag
AG_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(SDK_ROOT)/usr/lib/user-dynamic.mk
AG_WORK := $(abspath $(SRC_DIR)/..)
include $(AG_CONFIG_DIR)/ag-sources.mk

AG_CFLAGS := \
	--target=$(TARGET) -std=gnu11 -ffreestanding -fno-builtin \
	-ffile-prefix-map=$(AG_WORK)=. -fdebug-prefix-map=$(AG_WORK)=. \
	--sysroot=$(SDK_ROOT) -I$(AG_CONFIG_DIR) -I$(SRC_DIR) \
	-isystem $(DEPS_ROOT)/usr/include -isystem $(SDK_ROOT)/usr/include \
	-include $(AG_CONFIG_DIR)/ag_os01_compat.h \
	-D__OS01__ -D_GNU_SOURCE -D_FILE_OFFSET_BITS=64 -DPCRE2_STATIC \
	-O2 -fno-asynchronous-unwind-tables -fno-unwind-tables \
	-fstack-protector-strong -ffunction-sections -fdata-sections $(ARCH_FLAGS) \
	-Wno-unused-parameter -Wno-sign-compare -Wno-unused-function \
	-Wno-missing-braces -Wno-format-nonliteral

AG_OBJS := \
	$(patsubst %.c,$(OUT_DIR)/obj/%.o,$(AG_SRCS)) \
	$(OUT_DIR)/obj/os01/ag_os01_compat.o

.PHONY: ag
ag: $(OUT_DIR)/ag.elf $(OUT_DIR)/LICENSE

$(OUT_DIR)/obj/%.o: $(SRC_DIR)/%.c
	@mkdir -p $(dir $@)
	$(CC) $(AG_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj/os01/ag_os01_compat.o: $(AG_CONFIG_DIR)/ag_os01_compat.c
	@mkdir -p $(dir $@)
	$(CC) $(AG_CFLAGS) -c $< -o $@

$(OUT_DIR)/ag.elf: $(AG_OBJS)
	$(CC) --target=$(TARGET) -fuse-ld=lld $(OS01_DYNAMIC_LDFLAGS) \
	  $(AG_OBJS) $(DEPS_ROOT)/usr/lib/libpcre2-8.a -lc -o $@

$(OUT_DIR)/LICENSE: $(AG_WORK)/LICENSE
	@mkdir -p $(dir $@)
	cp $< $@
