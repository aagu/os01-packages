# pcre2 recipe build description (invoked by build.py with a private tree).
# Required variables: SDK_ROOT, SRC_DIR (patched upstream src/ dir), OUT_DIR,
# CC, AR, TARGET, ARCH_FLAGS.
PKG_NAME := pcre2
PKG_OUTPUTS := pcre2-dev
PCRE2_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
PCRE2_WORK := $(abspath $(SRC_DIR)/..)
PCRE2_GEN_DIR := $(OUT_DIR)/gen
include $(PCRE2_CONFIG_DIR)/pcre2-sources.mk

PCRE2_CFLAGS := \
	--target=$(TARGET) -std=gnu11 -ffreestanding -fno-builtin \
	-ffile-prefix-map=$(PCRE2_WORK)=. -fdebug-prefix-map=$(PCRE2_WORK)=. \
	--sysroot=$(SDK_ROOT) -I$(PCRE2_CONFIG_DIR) -I$(PCRE2_GEN_DIR) -I$(SRC_DIR) \
	-isystem $(SDK_ROOT)/usr/include \
	-D__OS01__ -DHAVE_CONFIG_H -DPCRE2_CODE_UNIT_WIDTH=8 -DPCRE2_STATIC \
	-O2 -fno-asynchronous-unwind-tables -fno-unwind-tables \
	-fstack-protector-strong -ffunction-sections -fdata-sections $(ARCH_FLAGS) \
	-Wno-unused-parameter -Wno-sign-compare -Wno-unused-function

PCRE2_OBJS := \
	$(patsubst %.c,$(OUT_DIR)/obj/%.o,$(PCRE2_8_SRCS)) \
	$(OUT_DIR)/obj/pcre2_chartables.o

$(PCRE2_GEN_DIR)/pcre2.h: $(SRC_DIR)/pcre2.h.generic
	@mkdir -p $(PCRE2_GEN_DIR)
	cp $< $@

$(PCRE2_GEN_DIR)/pcre2_chartables.c: $(SRC_DIR)/pcre2_chartables.c.dist
	@mkdir -p $(PCRE2_GEN_DIR)
	cp $< $@

$(OUT_DIR)/obj/%.o: $(SRC_DIR)/%.c $(PCRE2_GEN_DIR)/pcre2.h
	@mkdir -p $(dir $@)
	$(CC) $(PCRE2_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj/pcre2_chartables.o: $(PCRE2_GEN_DIR)/pcre2_chartables.c $(PCRE2_GEN_DIR)/pcre2.h
	@mkdir -p $(dir $@)
	$(CC) $(PCRE2_CFLAGS) -c $< -o $@

$(OUT_DIR)/target/usr/lib/libpcre2-8.a: $(PCRE2_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcsD $@ $^

.PHONY: pcre2-dev
pcre2-dev: $(OUT_DIR)/target/usr/lib/libpcre2-8.a $(PCRE2_GEN_DIR)/pcre2.h
	@mkdir -p $(OUT_DIR)/target/usr/include $(OUT_DIR)/target/usr/share/licenses/pcre2
	cp $(PCRE2_GEN_DIR)/pcre2.h $(OUT_DIR)/target/usr/include/pcre2.h
	cp $(PCRE2_WORK)/LICENCE.md $(OUT_DIR)/target/usr/share/licenses/pcre2/LICENCE.md
