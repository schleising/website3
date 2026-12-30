# Test-only image for the feed-tests service: the production `fastapi`
# image only carries fastapi/requirements.txt, but the backend suite
# imports backend packages (pywebpush, feedparser, requests, ...), so
# install both requirement files. Context is the repo root.
FROM python:3-alpine AS build

RUN apk update && \
    apk add build-base libffi-dev git

COPY fastapi/requirements.txt /tmp/fastapi-requirements.txt
COPY backend/requirements.txt /tmp/backend-requirements.txt
RUN pip install --no-cache-dir --prefix=/install \
    -r /tmp/fastapi-requirements.txt \
    -r /tmp/backend-requirements.txt

FROM python:3-alpine

COPY --from=build /install /usr/local

WORKDIR /
