# ca-certificates recipe: Mozilla NSS root CA bundle published by curl.se.
PKG_NAME := ca-certificates
PKG_OUTPUTS := ca-certificates
CA_BUNDLE_SRC := $(SRC_DIR)/cacert-2026-12-03.pem

.PHONY: ca-certificates
ca-certificates: $(OUT_DIR)/ca-certificates.crt

$(OUT_DIR)/ca-certificates.crt: $(CA_BUNDLE_SRC)
	@mkdir -p "$(OUT_DIR)"
	cp "$<" "$@"
