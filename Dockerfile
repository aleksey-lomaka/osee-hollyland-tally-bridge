# Используем минимальный Alpine Linux
FROM python:3.9-alpine

WORKDIR /app

# Копируем скрипт (зависимостей нет, поэтому requirements.txt не нужен)
COPY tally_bridge.py .

# Открываем порты:
# 19018/udp - OSEE Protocol
# 8099/tcp  - vMix Emulation (Hollyland)
# 9090/tcp  - Web Dashboard
EXPOSE 19018/udp
EXPOSE 8099/tcp
EXPOSE 9090/tcp

# Запуск с отключенной буферизацией вывода
CMD ["python", "-u", "tally_bridge.py"]