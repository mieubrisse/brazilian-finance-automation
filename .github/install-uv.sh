#!/usr/bin/env bash
# Installs one exact uv on a GitHub runner, checked against its hash.
#
# The workflows call this instead of the astral-sh/setup-uv action, so that no
# third-party action runs beside the YNAB and Pluggy secrets.
#
# To raise uv, change both constants together. Each release publishes the hash
# as <archive>.sha256, and `gh attestation verify <archive> --repo astral-sh/uv`
# proves that the archive was built there.

set -euo pipefail

UV_VERSION="0.14.0"
UV_SHA256="5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9"

UV_PLATFORM="uv-x86_64-unknown-linux-gnu"
ARCHIVE_URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_PLATFORM}.tar.gz"

install_dirpath="${RUNNER_TEMP}/uv"
archive_filepath="${RUNNER_TEMP}/uv.tar.gz"

curl --fail --silent --show-error --location --retry 3 --output "${archive_filepath}" "${ARCHIVE_URL}"
echo "${UV_SHA256}  ${archive_filepath}" | sha256sum --check
mkdir -p "${install_dirpath}"
tar --extract --gzip --file "${archive_filepath}" --directory "${install_dirpath}" --strip-components=1
echo "${install_dirpath}" >> "${GITHUB_PATH}"
"${install_dirpath}/uv" --version
