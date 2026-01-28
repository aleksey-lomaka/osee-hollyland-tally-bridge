FROM python:3.9-alpine
WORKDIR /app
COPY tally_bridge.py .

# OSEE UDP
EXPOSE 19018/udp

# vMix TCP
EXPOSE 8099/tcp

# Web UI
EXPOSE 9090/tcp

CMD ["python", "-u", "tally_bridge.py"]