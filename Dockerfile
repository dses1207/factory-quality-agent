FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY spc ./spc
COPY quality_api ./quality_api
COPY agent ./agent
COPY knowledge ./knowledge
COPY config ./config
COPY evals ./evals
COPY tests ./tests
COPY pytest.ini ./
RUN useradd --create-home app && mkdir -p /app/data && chown app /app/data
USER app
