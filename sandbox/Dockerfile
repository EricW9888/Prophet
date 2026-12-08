# The analysis sandbox: model-written Python runs here, never in Prophet.
# The container runs with no network, a read-only root filesystem, no Linux
# capabilities, a non-root user and CPU, memory, process and time limits
# (backend/investos/services/analysis_sandbox.py). Data arrives read-only.
FROM python:3.12-slim

RUN pip install --no-cache-dir \
        duckdb==1.4.2 \
        numpy==2.3.5 \
        pandas==2.3.3 \
        scipy==1.16.3 \
        statsmodels==0.14.5 \
        scikit-learn==1.7.2 \
    && useradd --create-home --uid 10001 analyst

USER analyst
WORKDIR /work
