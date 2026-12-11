#!/bin/bash -e
# Install the node into the image with the same script a manual install uses (setup-pi.sh).
# files/repo is filled by node/image/build.sh (node/ with real files instead of symlinks, VERSION).
rm -rf "${ROOTFS_DIR}/tmp/mtf-src"
cp -a files/repo "${ROOTFS_DIR}/tmp/mtf-src"
on_chroot << EOF2
/tmp/mtf-src/node/setup/setup-pi.sh --src /tmp/mtf-src --chroot
passwd -l ${FIRST_USER_NAME}
EOF2
rm -rf "${ROOTFS_DIR}/tmp/mtf-src"
