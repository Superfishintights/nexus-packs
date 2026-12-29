FROM python:3.13-slim AS builder
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
RUN python -m pip wheel --disable-pip-version-check --no-cache-dir --only-binary=:all: --wheel-dir /wheels .

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 FASTMCP_CHECK_FOR_UPDATES=off NEXUS_PACKS_HOME=/data
COPY --from=builder /wheels /wheels
RUN python -m pip install --disable-pip-version-check --no-cache-dir --no-index --find-links=/wheels nexus-packs \
    && python -m pip check \
    && rm -r /wheels \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin gateway \
    && install -d -m 700 -o gateway -g gateway /data
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "nexus_packs.container"]
