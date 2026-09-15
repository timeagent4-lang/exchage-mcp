# Optional deployment recipe; Linux/image build is NOT validated on this host.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.lock pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.lock
COPY ewsmcp ./ewsmcp
COPY ews_oa ./ews_oa
COPY LICENSE.upstream ./LICENSE.upstream
RUN pip install --no-cache-dir --no-deps . \
    && mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
ENV EWS_OA_HOST=0.0.0.0 EWS_OA_DATA_DIR=/data
EXPOSE 7805
ENTRYPOINT ["python", "-m", "ews_oa"]
