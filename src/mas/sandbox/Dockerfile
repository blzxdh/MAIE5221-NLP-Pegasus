# 沙箱镜像（负责人：A）
# 构建：docker build -t maie5221-mas-sandbox:latest -f src/mas/sandbox/Dockerfile .
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 预装常用依赖（断网容器里 pip install 会失败）
RUN pip install --no-cache-dir pytest requests pandas numpy

# 非 root 用户
RUN useradd -m -u 1000 sandbox && mkdir -p /workspace && chown sandbox:sandbox /workspace
USER sandbox
WORKDIR /workspace

CMD ["sleep", "infinity"]
