FROM python:3.11-slim

# `pip install` of the pinned upstream commit below needs git.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face Docker Spaces run the container as user 1000.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH
WORKDIR /home/user

# Install steps from strands-labs/strands-decider docs/inference.md:
#   "CPU only": torch from the CPU index skips the CUDA build.
#   Pins: `pip install torch==2.7.1 transformers==5.17.0 peft==0.21.0`.
# strands-decider is pinned to the upstream `main` commit whose docs and CLI were read.
# The PyPI release 0.3.0 does not have `--max-concurrency`; this commit does.
RUN pip install --no-cache-dir torch==2.7.1 --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir transformers==5.17.0 peft==0.21.0 \
    "strands-decider @ git+https://github.com/strands-labs/strands-decider.git@1ace5aaa86a8c59d949ac97810f9f2e3b79a1ff8"

EXPOSE 7860

# The upstream server, as documented (docs/inference.md, Serve):
#   --device cpu          no GPU on this Space
#   --host 0.0.0.0        so the Space's proxy can reach it (default is 127.0.0.1)
#   --port 7860           the Space's app_port
#   --max-concurrency 1   "a small N (a few) keeps most of the throughput"; the rest wait
# Warmup stays on (the default): /health and /ping fail until the model is ready.
CMD ["strands-decider", "serve", "StrandsAgents/strands-decider-2B-qwen3.5-v1-2610", "--device", "cpu", "--host", "0.0.0.0", "--port", "7860", "--max-concurrency", "1"]
