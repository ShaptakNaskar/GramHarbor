FROM python:3.14-slim-trixie

ARG APP_UID=10001
ARG APP_GID=10001
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GRAMHARBOR_ENV=/run/gramharbor/runtime.env

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg 7zip rclone espeak-ng zbar-tools \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g "$APP_GID" gramharbor \
    && useradd -m -u "$APP_UID" -g "$APP_GID" gramharbor

WORKDIR /opt/gramharbor
COPY pyproject.toml .
COPY README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY gramharbor/ gramharbor/
RUN chmod -R a+rX /opt/gramharbor \
    && python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir .

USER gramharbor
ENTRYPOINT ["python", "-m", "gramharbor.main"]
