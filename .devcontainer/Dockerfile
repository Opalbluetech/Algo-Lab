# Codespaces image: Python 3.13, WineHQ stable (runs Windows Python and MetaTrader 5), a virtual screen
# (Xvfb) with VNC and noVNC for the one-time MT5 login, and Chromium.
# Debian bookworm, not Ubuntu: Ubuntu's chromium package is a snap, which does not run in a container.
FROM mcr.microsoft.com/devcontainers/python:1-3.13-bookworm

ENV DEBIAN_FRONTEND=noninteractive

RUN dpkg --add-architecture i386 \
 && mkdir -pm755 /etc/apt/keyrings \
 && wget -qO /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key \
 && wget -qNP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources \
 && apt-get update \
 && apt-get install -y --install-recommends winehq-stable \
 && apt-get install -y --no-install-recommends \
      winetricks cabextract p7zip-full winbind \
      xvfb x11vnc novnc websockify procps \
      chromium \
 && rm -rf /var/lib/apt/lists/*
