include $(TOPDIR)/rules.mk

PKG_NAME:=taosync
PKG_VERSION:=0.5.4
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
