# syntax=docker/dockerfile:1

# Certbot with the IONOS DNS plugin. scripts/renew-cert.sh builds this and runs it to get or
# renew Cashcove's certificate; it isn't part of the Cashcove container.

# certbot/certbot v5.12.1, pinned by digest.
FROM certbot/certbot@sha256:413b8d8eecba42541b89c2e0fa9bcc858ac110447371a7f4fd79b789283344dc

# Alpine's newest security fixes, then the plugin. pip goes afterwards: nothing installs
# anything at run time, and it carries a list of old vendored code that scanners report.
# The script and CI pass the week or the day here, so cached fixes are refreshed.
ARG APK_REFRESH=""
RUN --mount=type=bind,source=requirements.txt,target=/requirements.txt \
    echo "apk refresh: ${APK_REFRESH:-none}" && apk upgrade --no-cache \
    && pip install --no-cache-dir --no-deps --only-binary :all: --require-hashes \
        -r /requirements.txt \
    && pip uninstall --yes pip

# The script runs it as the person who started it, so the files it writes are theirs.
USER 65532:65532
