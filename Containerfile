# Classroom demo image (linux/amd64). Not for experiment data. See container/README.md.
# Versions are the ones the project was tested with; base images are pinned by digest.

# python:3.14.10-slim-trixie
FROM docker.io/library/python@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS python

# node:26.15.1-trixie-slim
FROM docker.io/library/node@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS node
RUN npm install --global --omit=dev --no-audit --no-fund node-red@5.0.12

# eclipse-temurin:8u514-b01-jre-noble
FROM docker.io/library/eclipse-temurin@sha256:38b3e9d4502b41b7121d487d21d9ecaec97a785f3db956d5016234f621e9b72a AS java

# Official OM2M 1.4.1, from the URL and with the checksum in om2m/README.md.
FROM python AS om2m
RUN python - <<'EOF'
import hashlib, pathlib, urllib.request, zipfile
url = "https://download.eclipse.org/om2m/releases/1.4.1/eclipse-om2m-v1-4-1.zip"
expected = "6a598b120f7a4b62ac11997fd26331f29229eb853050fdf4912bf42d53e67bdf"
archive = pathlib.Path("/tmp/om2m.zip")
urllib.request.urlretrieve(url, archive)
actual = hashlib.sha256(archive.read_bytes()).hexdigest()
if actual != expected:
    raise SystemExit(f"OM2M zip SHA-256 mismatch: {actual}")
with zipfile.ZipFile(archive) as z:
    z.extractall("/tmp/om2m")
(folder,) = pathlib.Path("/tmp/om2m").glob("**/in-cse")
folder.rename("/opt/in-cse")
EOF

FROM python
COPY --from=java /opt/java/openjdk /opt/java/openjdk
COPY --from=node /usr/local/bin/node /usr/local/bin/node
# The Node.js binary needs libatomic, which the Python base does not ship.
COPY --from=node /usr/lib/x86_64-linux-gnu/libatomic.so.1 /usr/lib/x86_64-linux-gnu/libatomic.so.1
COPY --from=node /usr/local/lib/node_modules/node-red /usr/local/lib/node_modules/node-red
COPY --from=om2m /opt/in-cse /opt/om2m/in-cse
WORKDIR /app
COPY . /app
RUN ln -s ../lib/node_modules/node-red/red.js /usr/local/bin/node-red \
    && chmod 0755 /app/container/demo.py \
    && ln -s /app/container/demo.py /usr/local/bin/demo \
    && useradd --create-home --uid 10001 demo \
    && mkdir -p runtime config/secrets controller/.node-red \
    && chown demo runtime config config/secrets controller/.node-red
ENV OM2M_JAVA=/opt/java/openjdk/bin/java \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.title="oneM2M failover demo" \
      org.opencontainers.image.version="3"
USER demo
EXPOSE 8000
ENTRYPOINT ["demo"]
CMD ["serve"]
