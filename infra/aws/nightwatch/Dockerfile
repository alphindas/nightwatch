# NightWatch itself, as a Lambda container image. Build from the repository root:
#   docker buildx build --platform linux/amd64 --provenance=false \
#     -f infra/aws/nightwatch/Dockerfile -t nightwatch --load .
FROM public.ecr.aws/lambda/python:3.12

# Only /tmp can be written on Lambda. The second setting stops LiteLLM downloading a price list.
ENV HOME=/tmp LITELLM_LOCAL_MODEL_COST_MAP=True PYTHONDONTWRITEBYTECODE=1

COPY pyproject.toml /build/
COPY nightwatch /build/nightwatch
RUN pip install --no-cache-dir "/build[aws,groq]" && rm -rf /build

CMD ["nightwatch.online.handler.handler"]
