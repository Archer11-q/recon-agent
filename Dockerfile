# 单机 CLI 复现镜像（不做公网部署；API key 仅在运行时注入，绝不打进镜像）
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PY=python

WORKDIR /app

# 先装依赖以充分利用 Docker 层缓存
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 仅拷入代码、配置与脚本；data/ 与 docs/ 在运行时通过 volume 挂载持久化
COPY configs/ /app/configs/
COPY pipeline/ /app/pipeline/
COPY injector/ /app/injector/
COPY tools/ /app/tools/
COPY agent/ /app/agent/
COPY actions/ /app/actions/
COPY eval/ /app/eval/
COPY tests/ /app/tests/
COPY scripts/ /app/scripts/
COPY pytest.ini /app/pytest.ini
COPY data/PROVENANCE.md /app/data/PROVENANCE.md

CMD ["pytest", "-q"]
