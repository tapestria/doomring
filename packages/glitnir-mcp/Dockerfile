# Glitnir over HTTP on port 8030. Build it from the root of the repository:
#   docker build -f packages/glitnir-mcp/Dockerfile -t glitnir-mcp .
# The searches go by words alone, without the search model. Campaigns are in /data.
FROM python:3.12-slim AS build
RUN pip install --no-cache-dir uv==0.11.32
COPY . /src
RUN cd /src && UV_PROJECT_ENVIRONMENT=/app uv sync --frozen --no-dev --no-editable --package glitnir-mcp

FROM python:3.12-slim
COPY --from=build /app /app
RUN useradd -u 1000 glitnir && install -d -o glitnir /data
USER glitnir
ENV GLITNIR_MCP_DATA_DIR=/data
EXPOSE 8030
ENTRYPOINT ["/app/bin/glitnir-mcp", "--http", "--host=0.0.0.0"]
