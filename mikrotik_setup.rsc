# --- ИНСТРУКЦИЯ ПО УСТАНОВКЕ ПАКЕТА CONTAINER ---
# В большинстве роутеров Mikrotik поддержка контейнеров выключена или пакет не установлен.
# Выполните эти шаги ПЕРЕД запуском скрипта:
#
# 1. Проверьте архитектуру устройства: System -> Resources -> Architecture Name (для hAP ax2 это 'arm64').
# 2. Перейдите на https://mikrotik.com/download
# 3. Скачайте архив "Extra packages" для вашей архитектуры и версии RouterOS (Main package).
# 4. Распакуйте архив и найдите файл 'container-....npk'.
# 5. Перетащите файл .npk в окно Files вашего роутера (WinBox).
# 6. Перезагрузите роутер (/system reboot). Пакет установится автоматически.
#
# ВАЖНО: Активация режима контейнеров (Device Mode)
# После установки пакета нужно разрешить использование контейнеров.
# 7. Откройте New Terminal и введите: /system/device-mode/update container=yes
# 8. Следуйте инструкции на экране (обычно нужно нажать кнопку Reset на корпусе или выключить питание на 5 минут).
# ------------------------------------------------

# --- TALLY BRIDGE NETWORK SETUP ---
# Скрипт подготовки сетевого окружения для Tally Bridge
# Запускать на новом роутере ПОСЛЕ установки пакета container

# 1. Создание интерфейса VETH
# IP: 192.168.88.9 (статический адрес контейнера)
# Gateway: 192.168.88.1 (адрес самого роутера/шлюза)
/interface veth add name=veth-tally address=192.168.88.9/24 gateway=192.168.88.1

# 2. Добавление в Bridge
# Это подключает контейнер к общей локальной сети.
# Убедитесь, что ваш основной мост называется "bridge" (стандарт в Mikrotik)
/interface bridge port add bridge=bridge interface=veth-tally

# 3. Настройка переменных окружения (Envs)
# Создаем список переменных, даже если он пока пустой или базовый
/container envs remove [find name="tally_envs"] add name=tally_envs key=TZ value="Europe/Moscow" add name=tally_envs key=PYTHONUNBUFFERED value="1"

# 4. Настройка NAT (Firewall)
# В режиме Bridge (когда контейнер в общей сети 192.168.88.x)
# специальные правила NAT обычно НЕ нужны для общения внутри сети.
# Однако, проверим наличие основного Masquerade для доступа контейнера в интернет (если нужно)
# (Эта команда безопасна: она не добавит дубль, если правило с таким комментарием есть)
/ip firewall nat add action=masquerade chain=srcnat out-interface-list=WAN comment="defconf: masquerade" disabled=no

# 5. Увеличение таймаута для TCP (Опционально, для стабильности Hollyland)
/ip firewall connection tracking set tcp-established-timeout=1h

:log info "Tally Bridge network environment configured."