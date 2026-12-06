TAOSYNC_PACKAGE_DIR:=$(dir $(realpath $(lastword $(MAKEFILE_LIST))))
include $(TOPDIR)/rules.mk

PKG_NAME:=taosync
TAOSYNC_VERSION_FILE:=$(firstword $(wildcard $(TAOSYNC_DIST_DIR)/_internal/version.txt $(TAOSYNC_PACKAGE_DIR)../../version.txt))
TAOSYNC_VERSION?=$(shell head -n 1 "$(TAOSYNC_VERSION_FILE)" 2>/dev/null | cut -d, -f1 | tr -d '\r' | sed -E 's/^[[:space:]]+//;s/[[:space:]]+$$//;s/^[vV]//')
PKG_VERSION:=$(shell printf '%s\n' '$(TAOSYNC_VERSION)' | sed -E 's/^([0-9]+(\.[0-9]+)*)-(.*[-_.])?[bB][uU][iI][lL][dD]([0-9]+)$$/v\1~\4/;t;s/^([0-9]+(\.[0-9]+)*)-.*[^0-9]([0-9]+)$$/v\1~\3/;t;s/^([0-9]+(\.[0-9]+)*)$$/v\1/')
PKG_RELEASE:=1

PKG_LICENSE:=GPL-3.0-only
PKG_MAINTAINER:=dr34m <https://github.com/dr34m-cn/taosync>

include $(INCLUDE_DIR)/package.mk

define Package/taosync
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=TaoSync multi-cloud and local file synchronization service
  URL:=https://github.com/dr34m-cn/taosync
  DEPENDS:=@(x86_64||aarch64||arm||i386)
endef

define Package/taosync/description
  TaoSync is a multi-cloud and local file synchronization tool with a built-in WebUI.
endef

define Package/taosync/conffiles
/etc/config/taosync
endef

define Build/Compile
	$(if $(PKG_VERSION),,$(error Missing TaoSync version.txt or TAOSYNC_VERSION))
	case "$(strip $(shell cat "$(TAOSYNC_DIST_DIR)/_internal/build-target.txt" 2>/dev/null)):$(ARCH_PACKAGES)" in \
		openwrt-amd64:x86_64|openwrt-386:i386_*|openwrt-arm64:aarch64_*|openwrt-arm-v6:arm_arm1176jzf-s_vfp|openwrt-arm-v7:arm_cortex-a*) ;; \
		*) echo "TaoSync runtime does not match $(ARCH_PACKAGES)" >&2; exit 1 ;; \
	esac
endef

define Package/taosync/install
	$(INSTALL_DIR) $(1)/usr/lib/taosync
	$(if $(TAOSYNC_DIST_DIR),$(CP) $(TAOSYNC_DIST_DIR)/. $(1)/usr/lib/taosync/,$(error Set TAOSYNC_DIST_DIR to the PyInstaller OpenWrt onedir output))
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) ./files/taosync.sh $(1)/usr/bin/taosync
	$(INSTALL_DIR) $(1)/etc/config
	$(INSTALL_CONF) ./files/taosync.config $(1)/etc/config/taosync
	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./files/taosync.init $(1)/etc/init.d/taosync
endef

$(eval $(call BuildPackage,taosync))
