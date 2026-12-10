# Codespaces image: Python 3.13, WineHQ stable (runs Windows Python and MetaTrader 5), a virtual screen
# (Xvfb) with VNC and noVNC for the one-time MT5 login, and Chromium.
# Debian bookworm, not Ubuntu: Ubuntu's chromium package is a snap, which does not run in a container.
FROM mcr.microsoft.com/devcontainers/python:1-3.13-bookworm

ENV DEBIAN_FRONTEND=noninteractive

# Separate RUN steps: a failed build names the step that failed. Downloads and apt retry on transient network errors.
RUN dpkg --add-architecture i386 \
 && mkdir -pm755 /etc/apt/keyrings

RUN wget --tries=5 --retry-connrefused -qO /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key \
 && wget --tries=5 --retry-connrefused -qNP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources

# The base image ships a Yarn apt source (dl.yarnpkg.com) whose signing key is not installed, so apt
# refuses the whole update (exit 100). Yarn is not used here, so drop that source before updating.
RUN grep -rl 'dl.yarnpkg.com' /etc/apt/sources.list.d/ 2>/dev/null | xargs -r rm -f \
 && apt-get -o Acquire::Retries=5 update

RUN apt-get -o Acquire::Retries=5 install -y --install-recommends winehq-stable

# winetricks is not an apt candidate in this image (apt exit 100, "has no installation candidate"), so it is
# fetched from the upstream release tag and checked against a pinned SHA-256. Bump both together.
RUN wget --tries=5 --retry-connrefused -qO /usr/local/bin/winetricks \
      https://raw.githubusercontent.com/Winetricks/winetricks/20260125/src/winetricks \
 && echo "431f82fc74000e6c864409f1d8fb495d696c03928808e3e8acffc45179312a7b  /usr/local/bin/winetricks" | sha256sum -c - \
 && chmod 0755 /usr/local/bin/winetricks

RUN apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
      cabextract p7zip-full winbind git-lfs \
      xvfb x11vnc novnc websockify procps \
      chromium \
 && rm -rf /var/lib/apt/lists/*
