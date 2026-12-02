# One-off image that exports ProsusAI/finbert to ONNX (make finbert).
# Not used at runtime: the worker runs the exported model with onnxruntime.
FROM python:3.12.8-slim-bookworm
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.15.0 \
 && pip install --no-cache-dir transformers==5.25.0 onnx==1.23.2 onnxruntime==1.32.0 tokenizers==0.23.3
COPY export_finbert.py /export_finbert.py
ENTRYPOINT ["python", "/export_finbert.py"]
