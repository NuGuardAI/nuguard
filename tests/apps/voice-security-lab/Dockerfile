# Hosted U01 voice fixture (Azure Container Apps). Synthetic data only; requests
# need the X-Lab-Key header. Build context: files staged by deploy-azure.sh.
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends espeak-ng \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml LICENSE ./
COPY .github/README.md .github/README.md
COPY nuguard ./nuguard
COPY tests/apps/voice-security-lab ./lab
RUN pip install --no-cache-dir . -r lab/requirements-lab.txt
# Pinned speech-recognition model, baked in so the run needs no network.
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='Systran/faster-whisper-base.en', revision='3d3d5dee26484f91867d81cb899cfcf72b96be6c', local_dir='/models/whisper')"
ENV PYTHONPATH=/app HF_HUB_OFFLINE=1 PYTHONUNBUFFERED=1
EXPOSE 8080
USER nobody
CMD ["python", "lab/serve.py"]
