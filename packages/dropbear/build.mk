# Dropbear recipe build description (invoked by build.py with a private tree).
# Builds Dropbear + bundled libtomcrypt/libtommath directly with the OS01
# Clang/lld cross toolchain against the minimal SDK; no Autoconf is run.
PKG_NAME := dropbear
PKG_OUTPUTS := dropbear

DB_PACKAGE_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
DB_CFG := $(DB_PACKAGE_DIR)config
DB_SRC_ROOT := $(abspath $(SRC_DIR)/..)
include $(DB_CFG)/dropbear-sources.mk

DB_OBJ_DIR := $(OUT_DIR)/obj
DB_GUARD_H := $(OUT_DIR)/default_options_guard.h

DB_CFLAGS := \
	--target=$(TARGET) \
	-ffreestanding -fno-builtin \
	--sysroot=$(SDK_ROOT) \
	-isystem $(SDK_ROOT)/usr/include \
	-isystem $(DB_CFG)/include \
	-I$(DB_CFG) \
	-I$(OUT_DIR) \
	-I$(SRC_DIR) \
	-I$(DB_SRC_ROOT)/libtomcrypt/src/headers \
	-I$(DB_SRC_ROOT)/libtommath \
	-ffile-prefix-map=$(DB_SRC_ROOT)=. -fdebug-prefix-map=$(DB_SRC_ROOT)=. \
	-O2 -fno-asynchronous-unwind-tables -fno-unwind-tables \
	-fstack-protector-strong \
	-ffunction-sections -fdata-sections \
	$(ARCH_FLAGS) \
	-DDROPBEAR_SERVER=1 -DNDEBUG -DLOCALOPTIONS_H_EXISTS \
	-DLTC_NO_ASM -DLTM_NO_ASM -DUSE_LTM -DLTM_DESC \
	-Wno-unused-parameter -Wno-sign-compare -Wno-deprecated-declarations \
	-Wno-unused-function -Wno-unused-variable -Wno-implicit-fallthrough

DB_LDFLAGS := \
	--target=$(TARGET) -fuse-ld=lld \
	-static-pie -Wl,-pie -Wl,-Bstatic -nostdlib \
	-L$(SDK_ROOT)/usr/lib $(SDK_ROOT)/usr/lib/crt0.o \
	-Wl,--no-dynamic-linker \
	-Wl,-z,max-page-size=4096 -Wl,-z,text -Wl,-z,norelro \
	-Wl,--pack-dyn-relocs=none -Wl,--gc-sections \
	-Wl,-T,$(SDK_ROOT)/usr/lib/user-pie.ld

DB_SVR_OBJS := $(patsubst %.c,$(DB_OBJ_DIR)/src/%.o,$(DROPBEAR_SVR_SRCS))
DB_LTM_OBJS := $(patsubst %.c,$(DB_OBJ_DIR)/ltm/%.o,$(DROPBEAR_LTM_SRCS))
DB_LTC_OBJS := $(patsubst %.c,$(DB_OBJ_DIR)/ltc/%.o,$(DROPBEAR_LTC_SRCS)) \
               $(DB_OBJ_DIR)/ltc/src/ciphers/aes/aes_enc.o

.PHONY: dropbear
dropbear: $(OUT_DIR)/dropbear.elf $(OUT_DIR)/LICENSE

$(DB_GUARD_H): $(SRC_DIR)/default_options.h $(SRC_DIR)/ifndef_wrapper.sh
	@mkdir -p $(dir $@)
	sh $(SRC_DIR)/ifndef_wrapper.sh < $(SRC_DIR)/default_options.h > $@.tmp
	mv $@.tmp $@

$(DB_OBJ_DIR)/src/%.o: $(SRC_DIR)/%.c $(DB_CFG)/config.h $(DB_CFG)/localoptions.h $(DB_GUARD_H)
	@mkdir -p $(dir $@)
	$(CC) $(DB_CFLAGS) -c $< -o $@

$(DB_OBJ_DIR)/ltm/%.o: $(DB_SRC_ROOT)/libtommath/%.c $(DB_CFG)/config.h $(DB_GUARD_H)
	@mkdir -p $(dir $@)
	$(CC) $(DB_CFLAGS) -c $< -o $@

$(DB_OBJ_DIR)/ltc/%.o: $(DB_SRC_ROOT)/libtomcrypt/%.c $(DB_CFG)/config.h $(DB_GUARD_H)
	@mkdir -p $(dir $@)
	$(CC) $(DB_CFLAGS) -DLTC_SOURCE -c $< -o $@

$(DB_OBJ_DIR)/ltc/src/ciphers/aes/aes_enc.o: $(DB_SRC_ROOT)/libtomcrypt/src/ciphers/aes/aes.c $(DB_CFG)/config.h $(DB_GUARD_H)
	@mkdir -p $(dir $@)
	$(CC) $(DB_CFLAGS) -DLTC_SOURCE -DENCRYPT_ONLY -c $< -o $@

$(OUT_DIR)/libtommath.a: $(DB_LTM_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcs $@ $^

$(OUT_DIR)/libtomcrypt.a: $(DB_LTC_OBJS)
	@mkdir -p $(dir $@)
	$(AR) rcs $@ $^

$(OUT_DIR)/dropbear.elf: $(DB_SVR_OBJS) $(OUT_DIR)/libtomcrypt.a $(OUT_DIR)/libtommath.a
	@mkdir -p $(dir $@)
	$(CC) $(DB_LDFLAGS) \
	  $(DB_SVR_OBJS) \
	  $(OUT_DIR)/libtomcrypt.a \
	  $(OUT_DIR)/libtommath.a \
	  -lc -lm -o $@

$(OUT_DIR)/LICENSE: $(DB_SRC_ROOT)/LICENSE
	@mkdir -p $(dir $@)
	cp "$<" "$@"
