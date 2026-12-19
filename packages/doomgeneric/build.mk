# doomgeneric recipe build description (invoked by build.py with a private tree).
# Produces the patched 80-unit engine archive (normal and diagnostic builds),
# the patched source/header tree for adapters and host tests, and complete
# license/patch provenance notice files.
PKG_NAME := doomgeneric
PKG_OUTPUTS := doomgeneric-dev

DOOM_PACKAGE_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
DOOM_CFG_DIR := $(DOOM_PACKAGE_DIR)config
DOOM_WORK := $(abspath $(SRC_DIR)/..)
include $(DOOM_CFG_DIR)/doomgeneric-sources.mk

ifeq ($(words $(DOOMGENERIC_UNITS)),$(DOOMGENERIC_UNIT_COUNT))
else
$(error the doomgeneric unit list must contain exactly $(DOOMGENERIC_UNIT_COUNT) units, got $(words $(DOOMGENERIC_UNITS)))
endif

DOOM_COMMON_DEFS := -DNORMALUNIX -DLINUX -D_DEFAULT_SOURCE \
                    -DDOOMGENERIC_RESX=320 -DDOOMGENERIC_RESY=200 \
                    -DOS01_DOOM
DOOM_DIAG_DEFS := $(DOOM_COMMON_DEFS) -DOS01_DOOM_DIAG

DOOM_BASE_CFLAGS := \
	--target=$(TARGET) \
	-ffile-prefix-map=$(DOOM_WORK)=. -fdebug-prefix-map=$(DOOM_WORK)=. \
	-ffreestanding -fno-builtin -fstack-protector-strong \
	-fno-asynchronous-unwind-tables $(ARCH_FLAGS) \
	--sysroot=$(SDK_ROOT) -isystem $(SDK_ROOT)/usr/include \
	-I$(SRC_DIR)/doomgeneric \
	-I$(DOOM_CFG_DIR) \
	-Wall -Wextra -O2

DOOM_NORMAL_CFLAGS := $(DOOM_BASE_CFLAGS) $(DOOM_COMMON_DEFS)
DOOM_DIAG_CFLAGS := $(DOOM_BASE_CFLAGS) $(DOOM_DIAG_DEFS)

DOOM_NORMAL_OBJS := $(patsubst %.c,$(OUT_DIR)/obj/%.o,$(DOOMGENERIC_UNITS))
DOOM_DIAG_OBJS := $(patsubst %.c,$(OUT_DIR)/obj-diag/%.o,$(DOOMGENERIC_UNITS))

.PHONY: doomgeneric-dev
doomgeneric-dev: $(OUT_DIR)/libdoom-engine.a $(OUT_DIR)/libdoom-engine-diag.a \
                 $(OUT_DIR)/src/.stamp $(OUT_DIR)/notice/.stamp

$(OUT_DIR)/obj/%.o: $(SRC_DIR)/doomgeneric/%.c
	@mkdir -p $(dir $@)
	$(CC) $(DOOM_NORMAL_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-diag/%.o: $(SRC_DIR)/doomgeneric/%.c
	@mkdir -p $(dir $@)
	$(CC) $(DOOM_DIAG_CFLAGS) -c $< -o $@

$(OUT_DIR)/libdoom-engine.a: $(DOOM_NORMAL_OBJS)
	rm -f $@
	$(AR) rcs $@ $(DOOM_NORMAL_OBJS)

$(OUT_DIR)/libdoom-engine-diag.a: $(DOOM_DIAG_OBJS)
	rm -f $@
	$(AR) rcs $@ $(DOOM_DIAG_OBJS)

$(OUT_DIR)/src/.stamp: $(SRC_DIR)/doomgeneric/doomgeneric.c
	@mkdir -p $(OUT_DIR)/src
	rm -rf $(OUT_DIR)/src/doomgeneric
	cp -R $(SRC_DIR)/doomgeneric $(OUT_DIR)/src/doomgeneric
	touch $@

$(OUT_DIR)/notice/.stamp: $(DOOM_CFG_DIR)/prepare_doom_engine_notice.py \
                          $(DOOM_CFG_DIR)/doomgeneric.manifest \
                          $(DOOM_PACKAGE_DIR)patches/0005-os01-test-observe.patch
	rm -rf $(OUT_DIR)/notice
	mkdir -p $(OUT_DIR)/notice
	python3 $(DOOM_CFG_DIR)/prepare_doom_engine_notice.py \
	  --manifest $(DOOM_CFG_DIR)/doomgeneric.manifest \
	  --license $(SRC_DIR)/LICENSE \
	  --patch-dir $(DOOM_PACKAGE_DIR)patches \
	  --output-dir $(OUT_DIR)/notice
	touch $@
