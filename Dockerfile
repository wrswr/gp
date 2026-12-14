FROM debian:trixie-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH=/opt/venv/bin:$PATH \
    KRONOS_HOST=0.0.0.0 \
    KRONOS_PORT=7070 \
    KRONOS_DISABLE_TORCH=1 \
    KRONOS_SQLITE_PATH=/data/user/data/lumo_data.sqlite \
    KRONOS_USER_DIR=/data/user \
    KRONOS_RESULTS_DIR=/data/user/results \
    KRONOS_CONFIG_DIR=/data/user/config \
    HF_HOME=/data/user/models/huggingface \
    MODELSCOPE_CACHE=/data/user/models/modelscope

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates libgomp1 libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv

# The Web UI imports shared analysis services. Install the project's pinned-by-range
# runtime set so optional data/model features can be enabled without rebuilding.
COPY requirements.docker.txt /app/requirements.docker.txt
RUN python -m pip install --default-timeout=60 --retries=5 -i https://pypi.tuna.tsinghua.edu.cn/simple -r /app/requirements.docker.txt \
    && python -m playwright install --with-deps --only-shell chromium

# Keep the lightweight services CPU-only, but include the optional Kronos-mini
# runtime in the WebUI image. The app service explicitly enables model imports;
# worker services inherit KRONOS_DISABLE_TORCH=1 from this image by default.
COPY requirements.kronos.cpu.txt /app/requirements.kronos.cpu.txt
RUN python -m pip install --default-timeout=60 --retries=5 --index-url https://mirror.sjtu.edu.cn/pytorch-wheels/cpu/ "torch>=2.5.0" \
    && python -m pip install --default-timeout=60 --retries=5 -i https://pypi.tuna.tsinghua.edu.cn/simple -r /app/requirements.kronos.cpu.txt

COPY . /app

RUN mkdir -p /data/user/config /data/user/data /data/user/models /data/user/results \
    && python -c "import numpy, pandas, plotly, robyn, jinja2, efinance, tdxaidata; print('runtime imports: OK')"

EXPOSE 7070

HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7070/', timeout=3)" || exit 1

CMD ["python", "webui/run_robyn.py"]
