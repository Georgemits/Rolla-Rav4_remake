#!/bin/bash -e
# Install the node into the image with the same script a manual install uses (setup-pi.sh).
# files/repo is filled by node/image/build.sh (node/ with real files instead of symlinks, VERSION).
# /var/tmp, not /tmp: pi-gen's on_chroot mounts an empty tmpfs over the rootfs /tmp, hiding anything copied there.
rm -rf "${ROOTFS_DIR}/var/tmp/mtf-src"
cp -a files/repo "${ROOTFS_DIR}/var/tmp/mtf-src"
on_chroot << EOF2
/var/tmp/mtf-src/node/setup/setup-pi.sh --src /var/tmp/mtf-src --chroot
passwd -l ${FIRST_USER_NAME}
EOF2
rm -rf "${ROOTFS_DIR}/var/tmp/mtf-src"
