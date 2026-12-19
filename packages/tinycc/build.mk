# TinyCC recipe build description (invoked by build.py with a private tree).
# Builds /bin/tcc, libtcc1.a, crti.o/crtn.o plus the complete static dev SDK
# (libc headers/libs and crt objects taken from the verified SDK).
PKG_NAME := tinycc
PKG_OUTPUTS := tinycc

TINYCC_CFG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(TINYCC_CFG_DIR)/tcc-sources.mk

TINYCC_A64 := $(filter aarch64%,$(TARGET))
TINYCC_TARGET_DEF := $(if $(TINYCC_A64),-DTCC_TARGET_ARM64,-DTCC_TARGET_X86_64)
TINYCC_ARCH_SRCS := $(if $(TINYCC_A64),$(TINYCC_AARCH64_SRCS),$(TINYCC_X86_64_SRCS))

TINYCC_OBJ_DIR := $(OUT_DIR)/obj
TINYCC_LIB_OBJ_DIR := $(OUT_DIR)/lib-obj
TINYCC_C2STR := $(OUT_DIR)/tcc-c2str
TINYCC_DEFS_H := $(OUT_DIR)/tccdefs_.h

TINYCC_COMMON_CFLAGS := \
	--target=$(TARGET) \
	-ffreestanding -fno-builtin \
	--sysroot=$(SDK_ROOT) \
	-isystem $(SDK_ROOT)/usr/include \
	-I$(TINYCC_CFG_DIR) \
	-I$(OUT_DIR) \
	-I$(SRC_DIR) \
	-O2 -fno-asynchronous-unwind-tables -fno-unwind-tables \
	-fstack-protector-strong \
	-ffunction-sections -fdata-sections \
	$(ARCH_FLAGS) \
	-DNDEBUG -DONE_SOURCE=0 \
	$(TINYCC_TARGET_DEF) \
	-Wno-unused-parameter -Wno-sign-compare -Wno-unused-function \
	-Wno-unused-variable -Wno-implicit-fallthrough -Wno-pointer-sign \
	-Wno-missing-field-initializers -Wno-shift-negative-value

TINYCC_LDFLAGS := \
	--target=$(TARGET) -fuse-ld=lld \
	-static-pie -Wl,-pie -Wl,-Bstatic -nostdlib \
	-L$(SDK_ROOT)/usr/lib $(SDK_ROOT)/usr/lib/crt0.o \
	-Wl,--no-dynamic-linker \
	-Wl,-z,max-page-size=4096 -Wl,-z,text -Wl,-z,norelro \
	-Wl,--pack-dyn-relocs=none -Wl,--gc-sections \
	-Wl,-T,$(SDK_ROOT)/usr/lib/user-pie.ld

TINYCC_LIBTCC1_CFLAGS := \
	--target=$(TARGET) \
	-ffreestanding -fno-builtin -fno-PIC -fno-PIE \
	--sysroot=$(SDK_ROOT) \
	-isystem $(SDK_ROOT)/usr/include \
	-I$(TINYCC_CFG_DIR) \
	-I$(SRC_DIR) \
	-I$(SRC_DIR)/include \
	-O2 -fno-asynchronous-unwind-tables -fno-unwind-tables \
	$(if $(TINYCC_A64),,-mcmodel=small -mno-red-zone) \
	-Wno-unused-parameter -Wno-sign-compare -Wno-unused-function \
	-Wno-unused-variable

TINYCC_CORE_OBJS := $(patsubst %.c,$(TINYCC_OBJ_DIR)/%.o,$(TINYCC_CORE_SRCS))
TINYCC_ARCH_OBJS := $(patsubst %.c,$(TINYCC_OBJ_DIR)/%.o,$(TINYCC_ARCH_SRCS))
TINYCC_COMPAT_OBJ := $(TINYCC_OBJ_DIR)/tcc_os01_compat.o
TINYCC_ALL_OBJS := $(TINYCC_CORE_OBJS) $(TINYCC_ARCH_OBJS) $(TINYCC_COMPAT_OBJ)

TINYCC_LIBTCC1_C_SRCS := $(TINYCC_LIBTCC1_COMMON_C) \
	$(if $(TINYCC_A64),$(TINYCC_LIBTCC1_AARCH64_C),$(TINYCC_LIBTCC1_X86_64_C))
TINYCC_LIBTCC1_OBJS := \
	$(patsubst %.c,$(TINYCC_LIB_OBJ_DIR)/%.o,$(TINYCC_LIBTCC1_C_SRCS)) \
	$(patsubst %.S,$(TINYCC_LIB_OBJ_DIR)/%.o,$(TINYCC_LIBTCC1_COMMON_S))

TINYCC_INCLUDE_FILES := \
	float.h stdalign.h stdarg.h stdatomic.h stdbool.h \
	stddef.h stdnoreturn.h tgmath.h varargs.h

.PHONY: tinycc
tinycc: $(OUT_DIR)/tcc.elf $(OUT_DIR)/libtcc1.a \
        $(OUT_DIR)/crti.o $(OUT_DIR)/crtn.o \
        $(OUT_DIR)/sdk-include/.stamp $(OUT_DIR)/sdk-lib/.stamp \
        $(OUT_DIR)/tcc-include/.stamp $(OUT_DIR)/COPYING

$(TINYCC_C2STR): $(SRC_DIR)/conftest.c
	@mkdir -p $(dir $@)
	$(HOST_CC) -DC2STR $(SRC_DIR)/conftest.c -o $@

$(TINYCC_DEFS_H): $(TINYCC_C2STR) $(SRC_DIR)/include/tccdefs.h
	@mkdir -p $(dir $@)
	$(TINYCC_C2STR) $(SRC_DIR)/include/tccdefs.h $@

$(TINYCC_OBJ_DIR)/%.o: $(SRC_DIR)/%.c $(TINYCC_CFG_DIR)/config.h $(TINYCC_DEFS_H)
	@mkdir -p $(dir $@)
	$(CC) $(TINYCC_COMMON_CFLAGS) -c $< -o $@

$(TINYCC_COMPAT_OBJ): $(TINYCC_CFG_DIR)/tcc_os01_compat.c $(TINYCC_CFG_DIR)/config.h
	@mkdir -p $(dir $@)
	$(CC) $(TINYCC_COMMON_CFLAGS) -c $< -o $@

$(OUT_DIR)/tcc.elf: $(TINYCC_ALL_OBJS)
	$(CC) $(TINYCC_LDFLAGS) $(TINYCC_ALL_OBJS) -lc -lm -o $@

$(TINYCC_LIB_OBJ_DIR)/%.o: $(SRC_DIR)/lib/%.c $(TINYCC_CFG_DIR)/config.h
	@mkdir -p $(dir $@)
	$(CC) $(TINYCC_LIBTCC1_CFLAGS) -c $< -o $@

$(TINYCC_LIB_OBJ_DIR)/%.o: $(SRC_DIR)/lib/%.S
	@mkdir -p $(dir $@)
	$(CC) $(TINYCC_LIBTCC1_CFLAGS) -c $< -o $@

$(OUT_DIR)/libtcc1.a: $(TINYCC_LIBTCC1_OBJS)
	rm -f $@
	$(AR) rcs $@ $(TINYCC_LIBTCC1_OBJS)

$(OUT_DIR)/crti.o: $(TINYCC_CFG_DIR)/crti.S
	$(CC) --target=$(TARGET) -fno-PIC -fno-PIE -c $< -o $@

$(OUT_DIR)/crtn.o: $(TINYCC_CFG_DIR)/crtn.S
	$(CC) --target=$(TARGET) -fno-PIC -fno-PIE -c $< -o $@

$(OUT_DIR)/sdk-include/.stamp:
	@mkdir -p $(OUT_DIR)/sdk-include
	cp -R $(SDK_ROOT)/usr/include/. $(OUT_DIR)/sdk-include/
	touch $@

$(OUT_DIR)/sdk-lib/.stamp:
	@mkdir -p $(OUT_DIR)/sdk-lib
	cp $(SDK_ROOT)/usr/lib/crt0.o $(OUT_DIR)/sdk-lib/crt0.o
	cp $(SDK_ROOT)/usr/lib/libc.a $(OUT_DIR)/sdk-lib/libc.a
	cp $(SDK_ROOT)/usr/lib/libm.a $(OUT_DIR)/sdk-lib/libm.a
	touch $@

$(OUT_DIR)/tcc-include/.stamp: $(addprefix $(SRC_DIR)/include/,$(TINYCC_INCLUDE_FILES))
	@mkdir -p $(OUT_DIR)/tcc-include
	cp $(addprefix $(SRC_DIR)/include/,$(TINYCC_INCLUDE_FILES)) $(OUT_DIR)/tcc-include/
	touch $@

$(OUT_DIR)/COPYING: $(SRC_DIR)/COPYING
	cp $< $@
