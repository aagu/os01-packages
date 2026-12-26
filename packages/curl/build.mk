# CURL-6 recipe: static PIE HTTP/1.1 + HTTPS (mbedTLS) curl CLI built against
# the minimal SDK and digest-locked mbedtls-dev dependency.
PKG_NAME := curl
PKG_OUTPUTS := curl
CURL_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
CURL_BUILD_DIR := $(OUT_DIR)/build
CURL_MBEDTLS_SHIM := $(OUT_DIR)/mbedtls-shim
CURL_HOST := $(if $(filter aarch64%,$(TARGET)),aarch64-unknown-linux-gnu,x86_64-unknown-linux-gnu)
CURL_BUILD := $(shell uname -m)-pc-linux-gnu

CURL_CC_WRAPPER := $(OUT_DIR)/curl-cc
CURL_RANLIB := $(shell command -v llvm-ranlib 2>/dev/null || command -v ranlib 2>/dev/null || echo ranlib)
CURL_CFLAGS := -O2 $(ARCH_FLAGS) -fstack-protector-strong \
	-ffunction-sections -fdata-sections \
	-DMBEDTLS_USER_CONFIG_FILE='<mbedtls/os01_mbedtls_config.h>' \
	-include $(CURL_CONFIG_DIR)/curl_os01_compat.h
CURL_LDFLAGS := -fuse-ld=lld -static-pie -Wl,-pie -Wl,-Bstatic -nostdlib \
	-L$(SDK_ROOT)/usr/lib -L$(CURL_MBEDTLS_SHIM)/lib $(SDK_ROOT)/usr/lib/crt0.o \
	-Wl,--no-dynamic-linker -Wl,-z,max-page-size=4096 \
	-Wl,-z,text -Wl,-z,norelro -Wl,--pack-dyn-relocs=none \
	-Wl,--gc-sections -Wl,-T,$(SDK_ROOT)/usr/lib/user-pie.ld
CURL_CONFIGURE_ARGS := $(shell cat $(CURL_CONFIG_DIR)/curl-configure.flags | sed -e 's/#.*//')

.PHONY: curl
curl: $(OUT_DIR)/curl.elf $(OUT_DIR)/COPYING

$(OUT_DIR)/curl.elf: $(SRC_DIR)/configure $(CURL_CONFIG_DIR)/curl_os01_compat.h $(CURL_CONFIG_DIR)/curl-configure.flags $(CURL_CONFIG_DIR)/os01_udivti3.c
	@rm -rf "$(CURL_BUILD_DIR)" "$(CURL_MBEDTLS_SHIM)"
	@mkdir -p "$(CURL_BUILD_DIR)" "$(CURL_MBEDTLS_SHIM)/lib"
	@test -f "$(DEPS_ROOT)/usr/lib/libmbedtls.a"
	@ln -s "$(DEPS_ROOT)/usr/include" "$(CURL_MBEDTLS_SHIM)/include"
	@cp "$(DEPS_ROOT)/usr/lib/libmbedtls.a" "$(CURL_MBEDTLS_SHIM)/lib/libmbedtls.a"
	@rm -f "$(CURL_MBEDTLS_SHIM)/lib/libmbedx509.a" "$(CURL_MBEDTLS_SHIM)/lib/libmbedcrypto.a"
	@$(AR) rcs "$(CURL_MBEDTLS_SHIM)/lib/libmbedx509.a"
	@$(AR) rcs "$(CURL_MBEDTLS_SHIM)/lib/libmbedcrypto.a"
	@set -e; \
	printf '#!/bin/sh\nexec "%s" --target=%s --sysroot=%s -isystem %s "$$@"\n' \
	  "$(CC)" "$(TARGET)" "$(SDK_ROOT)" "$(SDK_ROOT)/usr/include" \
	  > "$(CURL_CC_WRAPPER)"; \
	chmod +x "$(CURL_CC_WRAPPER)"; \
	"$(CURL_CC_WRAPPER)" -O2 $(ARCH_FLAGS) -ffreestanding -fno-builtin -fno-stack-protector \
	  -c "$(CURL_CONFIG_DIR)/os01_udivti3.c" -o "$(CURL_MBEDTLS_SHIM)/os01_udivti3.o"; \
	"$(AR)" rcs "$(CURL_MBEDTLS_SHIM)/lib/libos01_udivti3.a" "$(CURL_MBEDTLS_SHIM)/os01_udivti3.o"; \
	cd "$(CURL_BUILD_DIR)"; \
	CC="$(CURL_CC_WRAPPER)" \
	AR="$(AR)" \
	RANLIB="$(CURL_RANLIB)" \
	CPPFLAGS="-I$(DEPS_ROOT)/usr/include -DMBEDTLS_USER_CONFIG_FILE='<mbedtls/os01_mbedtls_config.h>'" \
	LIBS="-lmbedtls -los01_udivti3 -lc -lm" \
	CFLAGS="$(CURL_CFLAGS)" \
	LDFLAGS="$(CURL_LDFLAGS)" \
	"$(SRC_DIR)/configure" --host="$(CURL_HOST)" --build="$(CURL_BUILD)" \
	  --prefix=/usr --with-mbedtls="$(CURL_MBEDTLS_SHIM)" \
	  $(CURL_CONFIGURE_ARGS) > configure.log 2>&1 \
	  || { cat configure.log >&2; exit 1; }
	@$(MAKE) -C "$(CURL_BUILD_DIR)/lib" CC="$(CURL_CC_WRAPPER)"
	@$(MAKE) -C "$(CURL_BUILD_DIR)/src" CC="$(CURL_CC_WRAPPER)" curl
	@cp "$(CURL_BUILD_DIR)/src/curl" "$@"

$(OUT_DIR)/COPYING: $(SRC_DIR)/COPYING
	@cp "$<" "$@"
