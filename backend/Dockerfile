# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Docker official image mirrored on Amazon ECR Public (avoids pulling from Docker Hub)
FROM public.ecr.aws/docker/library/python:3.12-slim

# Build tools for Python packages that compile native extensions (e.g. fasttext)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    python3-dev \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir setuptools wheel

WORKDIR /app

# Copy requirements first to leverage Docker cache
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Create an unprivileged user to run the app (avoids running the container as root)
RUN useradd --create-home --uid 1000 appuser

# Copy application code
COPY --chown=appuser:appuser . .

USER appuser

# Expose the port the app runs on
EXPOSE 8080

# Command to run the application with unbuffered output
# -u flag ensures stdout/stderr are unbuffered for real-time logging
CMD ["python", "-u", "main.py"]
