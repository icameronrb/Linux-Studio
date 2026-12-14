#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGE_PKG="${ROOT_DIR}/debian/usr/lib/python3/dist-packages/linux_studio"

rm -rf "${STAGE_PKG}"
mkdir -p "${STAGE_PKG}"
cp "${ROOT_DIR}"/linux_studio/*.py "${STAGE_PKG}/"

chmod 0755 "${ROOT_DIR}/debian/DEBIAN/postinst"
chmod 0755 "${ROOT_DIR}/debian/DEBIAN/postrm"
chmod 0755 "${ROOT_DIR}/debian/usr/bin/linux-studio"
chmod 0755 "${ROOT_DIR}/debian/usr/bin/linux-studio-helper"

# Update Installed-Size (in KiB) for PackageKit / Ubuntu App Center
INSTALLED_KB=$(du -sk --exclude="${ROOT_DIR}/debian/DEBIAN" "${ROOT_DIR}/debian" | awk '{print $1}')
if grep -q '^Installed-Size:' "${ROOT_DIR}/debian/DEBIAN/control"; then
    sed -i "s/^Installed-Size:.*/Installed-Size: ${INSTALLED_KB}/" "${ROOT_DIR}/debian/DEBIAN/control"
else
    sed -i "/^Architecture:/a Installed-Size: ${INSTALLED_KB}" "${ROOT_DIR}/debian/DEBIAN/control"
fi

OUT_DEB="${ROOT_DIR}/linux-studio_1.0.1_all.deb"
dpkg-deb --build --root-owner-group "${ROOT_DIR}/debian" "${OUT_DEB}"
echo "Built package: ${OUT_DEB}"
