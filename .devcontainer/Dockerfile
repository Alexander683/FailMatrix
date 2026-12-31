FROM ghcr.io/astral-sh/uv:0.11.30 AS uv
FROM mcr.microsoft.com/devcontainers/python:1-3.11-bookworm
COPY --from=uv /uv /usr/local/bin/uv
