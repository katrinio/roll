FROM python:3.12-slim

# setuptools-scm cannot see git in the build context; scripts/deploy.sh passes the version.
ARG ROLL_VERSION=0.0.0
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN SETUPTOOLS_SCM_PRETEND_VERSION="$ROLL_VERSION" pip install --no-cache-dir ".[server]" \
    && rm -rf /app/src

EXPOSE 8000
CMD ["rl", "serve", "--archive", "/data", "--port", "8000"]
