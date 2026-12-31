# Debians shairport-sync kann nur klassisches AirPlay, für AirPlay 2 bauen wir es selbst.
FROM debian:trixie-slim AS airplay2
RUN apt-get update && apt-get install -y --no-install-recommends \
        autoconf automake build-essential ca-certificates git libavahi-client-dev libavcodec-dev \
        libavformat-dev libavutil-dev libconfig-dev libgcrypt-dev libglib2.0-dev libplist-dev \
        libplist-utils libpopt-dev libpulse-dev libsodium-dev libsoxr-dev libssl-dev \
        libswresample-dev libtool pkg-config systemd-dev uuid-dev xxd
RUN git clone --depth 1 -b 1.2.9 https://github.com/mikebrady/nqptp /src/nqptp \
    && cd /src/nqptp && autoreconf -fi && ./configure && make -j4 \
    && install -D -s nqptp /out/nqptp
RUN git clone --depth 1 -b 5.9 https://github.com/mikebrady/shairport-sync /src/shairport-sync \
    && cd /src/shairport-sync && autoreconf -fi \
    && ./configure --sysconfdir=/etc --with-airplay-2 --with-avahi --with-dbus-interface \
        --with-metadata --with-pulseaudio --with-soxr --with-ssl=openssl \
    && make -j4 && install -D -s shairport-sync /out/shairport-sync-airplay2

FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        avahi-daemon \
        curl \
        dbus-daemon \
        libavcodec61 \
        libavformat61 \
        libgcrypt20 \
        libplist-2.0-4 \
        libsodium23 \
        libswresample5 \
        libuuid1 \
        pulseaudio-utils \
        python3 \
        python3-aiohttp \
        python3-dbus-fast \
        shairport-sync \
    && rm -rf /var/lib/apt/lists/*

COPY --from=airplay2 /out/ /usr/local/bin/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY bridge/ bridge/
CMD ["python3", "-m", "bridge"]
