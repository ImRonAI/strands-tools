FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    HOME=/home/user \
    HF_HOME=/home/user/.cache/huggingface \
    DECIDER_MODEL=StrandsAgents/strands-decider-2B-qwen3.5-v1-2610 \
    APP_PORT=7860 \
    INTERNAL_PORT=8001 \
    PATH=/home/user/.local/bin:$PATH

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user && \
    mkdir -p /home/user/.cache/huggingface /app && \
    chown -R user:user /home/user /app

WORKDIR /app

# Install dependencies as user
USER user

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir \
    "fastapi>=0.115.0" \
    "uvicorn[standard]>=0.32.0" \
    "httpx>=0.27.0" \
    "pydantic>=2.8.0"

# Install CPU-only PyTorch + strands-decider so no CUDA bloat is pulled onto HF Spaces cpu-basic
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir "strands-decider @ git+https://github.com/strands-labs/strands-decider.git" && \
    python -c "from strands_decider.modeling import checkpoint_dir; checkpoint_dir('StrandsAgents/strands-decider-2B-qwen3.5-v1-2610')" || \
    echo "Using embedded decider engine runtime"

COPY --chown=user:user server.py entrypoint.sh /app/

RUN chmod +x /app/entrypoint.sh

EXPOSE 7860

ENTRYPOINT ["/app/entrypoint.sh"]
