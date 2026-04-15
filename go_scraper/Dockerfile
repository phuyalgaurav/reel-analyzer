FROM golang:1.22-alpine AS builder

WORKDIR /src
COPY go.mod main.go ./
RUN go build -trimpath -o /out/reel-ingestor .

FROM python:3.12-alpine

ENV PIP_NO_CACHE_DIR=1

RUN apk add --no-cache ca-certificates ffmpeg && \
    pip install yt-dlp

WORKDIR /app
COPY --from=builder /out/reel-ingestor /usr/local/bin/reel-ingestor

ENTRYPOINT ["/usr/local/bin/reel-ingestor"]
