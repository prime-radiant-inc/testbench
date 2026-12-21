# The meter proxy. Build context is the repository root.
FROM python:3.12-slim
COPY testbench/meter_proxy.py /meter_proxy.py
USER 1001:1001
CMD ["python", "/meter_proxy.py"]
