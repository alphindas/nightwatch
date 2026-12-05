FROM python:3.12-slim

# Print logs straight away instead of holding them in a buffer.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080

WORKDIR /app

# Install libraries first, so Docker can reuse this layer when only the code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./transactions/

# For AWS Lambda only: this small AWS add-on turns each Lambda event into an ordinary web
# request to uvicorn on $PORT. Elsewhere (Cloud Run, your laptop) nothing ever starts it.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter
ENV AWS_LWA_READINESS_CHECK_PATH=/health

# Do not run as root.
RUN useradd --create-home appuser
USER appuser

# Cloud Run sets PORT. "exec" makes uvicorn receive the shutdown signal directly.
CMD ["sh", "-c", "exec uvicorn transactions.main:app --host 0.0.0.0 --port \"$PORT\" --no-access-log"]
