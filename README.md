OSEE <> Hollyland Tally Bridge (Mikrotik Docker Edition)

Легковесный сетевой мост для синхронизации Tally-индикации между видеомикшером OSEE GoStream и системой Hollyland Wireless Tally.

Проект специально оптимизирован для запуска в контейнере Docker на роутерах Mikrotik (RouterOS v7) с архитектурой ARM64 (например, hAP ax2).

🚀 Возможности

Протокольная трансляция: Преобразует проприетарный UDP протокол OSEE в протокол vMix (TCP), понятный для Hollyland.

Zero-Dependency: Написан на чистом Python 3.9 (Asyncio). Не требует установки тяжелых библиотек. Размер образа < 50 MB.

Low Latency: Использует TCP_NODELAY для мгновенной передачи статуса (<10ms).

Умная логика:

Auto-Discovery: Автоматически находит IP микшера OSEE и фиксирует его.

Red Only Mode: Игнорирует статус Preview (зеленый), передавая только Program (красный) для исключения ошибок индикации на Hollyland.

Watchdog: Автоматический сброс и переподключение при потере связи.

Heartbeat: Поддержание активности соединения с Hollyland.

Web Dashboard: Встроенный веб-интерфейс (порт 9090) для диагностики и мониторинга.

🛠 Установка

1. Сборка Docker образа (на ПК)

Вам понадобится Docker Desktop. Используйте buildx для кросс-компиляции под ARM64 (архитектура роутера).

# Удаляем старый билдер (если был)
docker buildx rm routeros-builder

# Создаем билдер
docker buildx create --name routeros-builder --driver docker-container --use

# Сборка и сохранение в .tar файл
docker buildx build --platform linux/arm64 -t tally-bridge:latest --load .
docker save -o tally-bridge.tar tally-bridge:latest


2. Установка на Mikrotik (RouterOS)

Загрузите файл tally-bridge.tar на роутер.

Выполните команды в терминале RouterOS:

# Создание сетевого интерфейса
/interface/veth/add name=veth-tally address=192.168.88.9/24 gateway=192.168.88.1
/interface/bridge/port/add bridge=bridge interface=veth-tally

# Настройка диска (В RAM для hAP ax2 или USB для других моделей)
/disk/add type=tmpfs tmpfs-max-size=100M slot=ramdisk

# Настройка переменных (опционально)
/container/envs/add list=tally_envs key=TZ value="Europe/Moscow"

# Развертывание контейнера
/container/add file=tally-bridge.tar interface=veth-tally envlist=tally_envs root-dir=ramdisk/tally cmd="python -u tally_bridge.py" logging=yes

# Запуск
/container/start [find tag="tally-bridge:latest"]


⚙️ Настройка

Откройте веб-интерфейс: http://192.168.88.9:9090 (замените на IP контейнера).

Убедитесь, что статус OSEE — Connected/Locked.

В настройках Hollyland Wireless Tally:

Выберите тип микшера: vMix.

IP адрес: 192.168.88.9 (IP контейнера).

Порт: 8099.

🔌 Технические детали

Порт OSEE: 19018 (UDP)

Порт Hollyland: 8099 (TCP, эмуляция vMix)

Порт Web UI: 9090 (TCP)

Карта каналов (Mapping):

OSEE Input 1 -> Hollyland Light 1

OSEE Input 2 -> Hollyland Light 2

OSEE Input 3 -> Hollyland Light 3

OSEE Input 4 -> Hollyland Light 4

📝 Лицензия

MIT License. Free to use.