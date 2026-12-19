# BusyBox recipe build description (invoked by build.py with a private tree).
# Builds /bin/busybox against the minimal SDK using the OS01 config template
# and applets/Kbuild.src overlay; no OS01 checkout or thirdpart tree is read.
PKG_NAME := busybox
PKG_OUTPUTS := busybox

BB_PACKAGE_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
BB_CFG := $(BB_PACKAGE_DIR)config
BB_A64 := $(filter aarch64%,$(TARGET))
BB_RESOURCE_DIR := $(shell $(CC) --target=$(TARGET) -print-resource-dir 2>/dev/null)
BB_JOBS := $(shell nproc 2>/dev/null || echo 2)
BB_BUILD := $(OUT_DIR)/busybox-src
BB_COMPILER := $(CC) --target=$(TARGET) -fuse-ld=lld
BB_ARCH_CFLAGS := $(if $(BB_A64),-fPIE -DBB_ARCH_FIXED_PAGESIZE=4096,-fPIE -mcmodel=small)
BB_LDFLAGS := -static-pie -Wl,-pie -Wl,-Bstatic -nostdlib \
	-L$(SDK_ROOT)/usr/lib $(SDK_ROOT)/usr/lib/crt0.o \
	-Wl,--no-dynamic-linker \
	-Wl,-z,max-page-size=4096 -Wl,-z,text -Wl,-z,norelro \
	-Wl,--pack-dyn-relocs=none -Wl,--gc-sections \
	-Wl,-T,$(SDK_ROOT)/usr/lib/user-pie.ld
BB_MAKE_EXTRA := CFLAGS_busybox="$(BB_LDFLAGS)"

.PHONY: busybox
busybox: $(OUT_DIR)/busybox.elf $(OUT_DIR)/LICENSE

$(OUT_DIR)/busybox.elf: $(SRC_DIR)/Makefile $(BB_CFG)/busybox.config.in $(BB_CFG)/applets/Kbuild.src
	@mkdir -p "$(OUT_DIR)"
	rm -rf "$(BB_BUILD)"
	cp -a "$(SRC_DIR)/." "$(BB_BUILD)/"
	cp "$(BB_CFG)/applets/Kbuild.src" "$(BB_BUILD)/applets/Kbuild.src"
	sed -e "s|@TARGET_INCLUDEDIR@|$(SDK_ROOT)/usr/include|g" \
	    -e "s|@TARGET_LIBDIR@|$(SDK_ROOT)/usr/lib|g" \
	    -e "s|@TARGET_LINKERSCRIPT@|$(SDK_ROOT)/usr/lib/user-pie.ld|g" \
	    -e "s|@CLANG_RESOURCE_DIR@|$(BB_RESOURCE_DIR)|g" \
	    -e "s|-I../../libc/include -I../../kernel/include ||" \
	    -e "s|-fstack-protector-strong|-fstack-protector-strong $(BB_ARCH_CFLAGS) -ffile-prefix-map=$(BB_BUILD)=.|g" \
	    -e "s|CONFIG_EXTRA_LDFLAGS=.*|CONFIG_EXTRA_LDFLAGS=\"\"|" \
	    -e "s|CONFIG_EXTRA_LDLIBS=.*|CONFIG_EXTRA_LDLIBS=\"c\"|" \
	    "$(BB_CFG)/busybox.config.in" > "$(BB_BUILD)/.config"
	env -i PATH="$$PATH" HOME="$${HOME:-/tmp}" TMPDIR="$${TMPDIR:-/tmp}" SOURCE_DATE_EPOCH=0 SKIP_STRIP=y \
	  $(MAKE) -j$(BB_JOBS) MAKEOVERRIDES= -C "$(BB_BUILD)" \
	  CC="$(BB_COMPILER)" LD="$(BB_COMPILER)" HOSTCC="$(HOST_CC)" silentoldconfig 2>/dev/null || \
	yes "" | env -i PATH="$$PATH" HOME="$${HOME:-/tmp}" TMPDIR="$${TMPDIR:-/tmp}" SOURCE_DATE_EPOCH=0 SKIP_STRIP=y \
	  $(MAKE) -j$(BB_JOBS) MAKEOVERRIDES= -C "$(BB_BUILD)" \
	  CC="$(BB_COMPILER)" LD="$(BB_COMPILER)" HOSTCC="$(HOST_CC)" oldconfig
	env -i PATH="$$PATH" HOME="$${HOME:-/tmp}" TMPDIR="$${TMPDIR:-/tmp}" SOURCE_DATE_EPOCH=0 SKIP_STRIP=y \
	  $(MAKE) -j$(BB_JOBS) MAKEOVERRIDES= -C "$(BB_BUILD)" \
	  CC="$(BB_COMPILER)" LD="$(BB_COMPILER)" HOSTCC="$(HOST_CC)" $(BB_MAKE_EXTRA)
	test -f "$(BB_BUILD)/busybox"
	cp "$(BB_BUILD)/busybox" "$(OUT_DIR)/busybox.elf"

$(OUT_DIR)/LICENSE: $(SRC_DIR)/LICENSE
	@mkdir -p "$(OUT_DIR)"
	cp "$<" "$@"
