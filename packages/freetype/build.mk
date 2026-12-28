# freetype 2.15.0 recipe build description (invoked by build.py with a private tree).
PKG_NAME := freetype
PKG_OUTPUTS := freetype-dev freetype-host
FT_CONFIG_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))config
include $(FT_CONFIG_DIR)/freetype-sources.mk

FT_COMMON_CFLAGS := \
	-std=gnu11 -O2 -w -DFT2_BUILD_LIBRARY \
	-DFT_CONFIG_OPTIONS_H='<ftoption.h>' \
	-DFT_CONFIG_MODULES_H='<ftmodule.h>' \
	-I$(FT_CONFIG_DIR) \
	-I$(SRC_DIR)/include

# Ensure -fPIC comes after $(ARCH_FLAGS) so it overrides -fPIE for shared + static PIE use.
FT_TARGET_CFLAGS := \
	--target=$(TARGET) --sysroot=$(SDK_ROOT) -isystem $(SDK_ROOT)/usr/include \
	-ffreestanding -fno-stack-protector -fno-asynchronous-unwind-tables \
	$(FT_COMMON_CFLAGS) $(ARCH_FLAGS) -fPIC

FT_HOST_CFLAGS := \
	$(FT_COMMON_CFLAGS)

FT_TARGET_OBJS := $(patsubst %.c,$(OUT_DIR)/obj-target/%.o,$(FT_SOURCES)) \
                  $(OUT_DIR)/obj-target/config/ftsystem_os01.o
FT_HOST_OBJS   := $(patsubst %.c,$(OUT_DIR)/obj-host/%.o,$(FT_SOURCES)) \
                  $(OUT_DIR)/obj-host/config/ftsystem_os01.o

$(OUT_DIR)/obj-target/%.o: $(SRC_DIR)/src/%.c
	@mkdir -p $(dir $@)
	$(CC) $(FT_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-target/config/ftsystem_os01.o: $(FT_CONFIG_DIR)/ftsystem_os01.c
	@mkdir -p $(dir $@)
	$(CC) $(FT_TARGET_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/%.o: $(SRC_DIR)/src/%.c
	@mkdir -p $(dir $@)
	$(HOST_CC) $(FT_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/obj-host/config/ftsystem_os01.o: $(FT_CONFIG_DIR)/ftsystem_os01.c
	@mkdir -p $(dir $@)
	$(HOST_CC) $(FT_HOST_CFLAGS) -c $< -o $@

$(OUT_DIR)/target/usr/lib/libfreetype.a: $(FT_TARGET_OBJS)
	@mkdir -p $(dir $@)
	@rm -f $@
	$(AR) rcs $@ $^

$(OUT_DIR)/host/usr/lib/libfreetype.a: $(FT_HOST_OBJS)
	@mkdir -p $(dir $@)
	@rm -f $@
	$(HOST_AR) rcs $@ $^

define FT_INSTALL_HEADERS
	@rm -rf $(1)
	@mkdir -p $(1)
	cp $(SRC_DIR)/include/ft2build.h $(1)/ft2build.h
	(cd $(SRC_DIR)/include && find freetype -path 'freetype/internal' -prune -o -type f -print) | while read rel; do \
		mkdir -p "$(1)/$$(dirname "$$rel")"; \
		cp "$(SRC_DIR)/include/$$rel" "$(1)/$$rel"; \
	done
	cp $(FT_CONFIG_DIR)/ftmodule.h $(1)/freetype/config/ftmodule.h
	cp $(FT_CONFIG_DIR)/ftoption.h $(1)/freetype/config/ftoption.h
endef

freetype-dev: $(OUT_DIR)/target/usr/lib/libfreetype.a
	$(call FT_INSTALL_HEADERS,$(OUT_DIR)/target/usr/include/freetype2)
	@mkdir -p $(OUT_DIR)/target/usr/share/licenses/freetype
	cp $(SRC_DIR)/docs/FTL.TXT $(OUT_DIR)/target/usr/share/licenses/freetype/FTL.TXT
	cp $(FT_CONFIG_DIR)/NOTICE $(OUT_DIR)/target/usr/share/licenses/freetype/NOTICE

freetype-host: $(OUT_DIR)/host/usr/lib/libfreetype.a
	$(call FT_INSTALL_HEADERS,$(OUT_DIR)/host/usr/include/freetype2)
