ARG PYTHON=scratch
ARG NODE=scratch
FROM ${NODE} AS ui
WORKDIR /ui
COPY frontend/ ./
RUN node node_modules/vite/bin/vite.js build
FROM scratch AS static
COPY --from=ui /ui/dist/ /
FROM ${PYTHON} AS deps
COPY packages/ /packages/
RUN PYTHONPATH=/packages python -B -c 'import asyncpg,argon2,alembic,uvicorn,fastapi,httpx,yaml,pydantic_settings'
FROM ${PYTHON} AS api
WORKDIR /gateway
COPY --from=deps /packages/ /opt/packages/
ENV PYTHONPATH=/opt/packages PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY app/ app/
COPY scripts/ scripts/
COPY alembic.ini entry.py ./
USER 10001:10001
RUN python -c 'import app.main, scripts.gwctl, scripts.identity'
ENTRYPOINT ["python", "entry.py"]
