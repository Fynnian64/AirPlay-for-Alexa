FROM airplay-for-alexa
RUN apt-get update \
    && apt-get install -y --no-install-recommends avahi-utils pulseaudio python3-venv \
    && python3 -m venv --system-site-packages /venv \
    && /venv/bin/pip install --quiet pyatv
COPY fake_bluez.py e2e.py /tests/
CMD ["/venv/bin/python", "/tests/e2e.py"]
