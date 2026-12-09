#!/usr/bin/env bash
set -euo pipefail

scripts="$(cd "$(dirname "$0")/../scripts" && pwd)"
workdir="$(mktemp -d)"
trap 'rm -rf "${workdir}"' EXIT
export KEYSTORE_PASS=test-password

for name in root intermediate product; do
  openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
    -keyout "${workdir}/${name}.key" -out "${workdir}/${name}.pem" \
    -days 1 -subj "/CN=${name}" >/dev/null 2>&1
done
cat "${workdir}/intermediate.pem" "${workdir}/root.pem" > "${workdir}/chain.pem"
# A product fullchain may repeat certificates already supplied in the CA chain.
cat "${workdir}/product.pem" "${workdir}/intermediate.pem" > "${workdir}/identity.pem"
/usr/bin/python3 "${scripts}/init-fed-truststore.py" "${workdir}/fed.jks" \
  "${workdir}/identity.pem" "${workdir}/chain.pem"
keytool -list -rfc -keystore "${workdir}/fed.jks" -storepass:env KEYSTORE_PASS \
  > "${workdir}/listed.pem"
[[ "$(grep -c 'BEGIN CERTIFICATE' "${workdir}/listed.pem")" == 3 ]]
for name in root intermediate product; do
  alias="$(openssl x509 -in "${workdir}/${name}.pem" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d :)"
  keytool -list -alias "${alias}" -keystore "${workdir}/fed.jks" \
    -storepass:env KEYSTORE_PASS >/dev/null
done
cp "${workdir}/fed.jks" "${workdir}/original.jks"
# Existing stores must be untouched, even if credentials or source files change.
KEYSTORE_PASS=different /usr/bin/python3 "${scripts}/init-fed-truststore.py" \
  "${workdir}/fed.jks" /missing/identity.pem /missing/chain.pem
cmp "${workdir}/original.jks" "${workdir}/fed.jks"

# A Federation Hub CA joins only when its fingerprint matches the configured one.
openssl req -new -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -keyout "${workdir}/hub.key" -out "${workdir}/hub.pem" -days 1 -subj "/CN=hub" >/dev/null 2>&1
hub_fingerprint="$(openssl x509 -in "${workdir}/hub.pem" -noout -fingerprint -sha256 | cut -d= -f2)"
hub() {
  TAK_FEDHUB_ADDRESS=fedhub.test TAK_FEDHUB_CA_FINGERPRINT="$1" TAK_FEDHUB_CA_PEM_B64="$2" \
    /usr/bin/python3 "${scripts}/init-fed-truststore.py" "${workdir}/$3.jks" \
    "${workdir}/identity.pem" "${workdir}/chain.pem"
}
hub "${hub_fingerprint}" "$(base64 -w0 "${workdir}/hub.pem")" hub
keytool -list -rfc -keystore "${workdir}/hub.jks" -storepass:env KEYSTORE_PASS > "${workdir}/hub-listed.pem"
[[ "$(grep -c 'BEGIN CERTIFICATE' "${workdir}/hub-listed.pem")" == 4 ]]
keytool -list -alias "$(tr -d : <<<"${hub_fingerprint}")" -keystore "${workdir}/hub.jks" \
  -storepass:env KEYSTORE_PASS >/dev/null
for case in wrong lower nopem; do
  fingerprint="${hub_fingerprint}" pem="$(base64 -w0 "${workdir}/hub.pem")"
  [[ ${case} == wrong ]] && fingerprint="$(openssl x509 -in "${workdir}/root.pem" -noout -fingerprint -sha256 | cut -d= -f2)"
  [[ ${case} == lower ]] && fingerprint="${hub_fingerprint,,}"
  [[ ${case} == nopem ]] && pem=""
  if hub "${fingerprint}" "${pem}" "${case}" 2>/dev/null; then
    echo "FAIL: hub CA accepted with ${case} input" >&2
    exit 1
  fi
  [[ ! -e "${workdir}/${case}.jks" ]]
done
echo "PASS: product and both CA certificates imported; existing truststore preserved; hub CA pinned"
