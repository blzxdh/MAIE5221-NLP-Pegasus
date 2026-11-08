# Build the shared image first, then from the repository root:
# docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
FROM maie5221-mas-sandbox:latest

USER root
RUN pip install --no-cache-dir ddgs==9.16.1 'beautifulsoup4>=4.12,<5'
# Install only the retrieval worker, not CAMEL or model credentials.
COPY agent2_day1_day2/agent2 /opt/agent2_source/agent2
RUN python -c "import pathlib,shutil,sysconfig; shutil.copytree('/opt/agent2_source/agent2', pathlib.Path(sysconfig.get_path('purelib'))/'agent2')" \
    && rm -rf /opt/agent2_source
USER sandbox
WORKDIR /workspace
