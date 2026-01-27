import asyncio
import socket
import json
import logging
import time
from collections import deque

# --- КОНФИГУРАЦИЯ ---
WEB_PORT = 9090
VMIX_PORT = 8099
OSEE_PORT = 19018

# --- КАРТА КАНАЛОВ ---
# OSEE Input -> Hollyland Light
CHANNEL_MAP = {1:1, 2:2, 3:3, 4:4}

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("TallyBridge")

class AppState:
    def __init__(self):
        self.osee_ip = None
        self.osee_connected_state = False
        self.hollyland_connected = False
        self.hollyland_client = None
        self.osee_last_rx_time = 0
        
        # 0=OFF, 1=PGM (Red), 2=PVW (Green)
        self.tally_status = [0, 0, 0, 0] 
        self.stats = {"osee_rx": 0, "osee_tx": 0, "hl_tx": 0}
        self.logs = deque(maxlen=50)

    def log(self, message, level="INFO"):
        t_str = time.strftime('%H:%M:%S')
        entry = f"{t_str} [{level}] {message}"
        print(entry)
        self.logs.append(entry)

state = AppState()

# --- HTTP SERVER (Web UI) ---
async def http_handler(reader, writer):
    try:
        req = await reader.readline()
        if not req: return
        method, path, _ = req.decode().split()
        
        if path == "/":
            response_body = HTML_TEMPLATE
            ctype = "text/html"
        elif path == "/api/status":
            # Watchdog: Сброс IP OSEE при таймауте > 5 сек
            now = time.time()
            if state.osee_connected_state and (now - state.osee_last_rx_time > 5.0):
                state.osee_connected_state = False
                state.osee_ip = None 
                state.log("OSEE Connection Lost (Timeout)", "WARNING")

            response_body = json.dumps({
                "osee_ip": state.osee_ip,
                "osee_connected": state.osee_connected_state,
                "hollyland_connected": state.hollyland_connected,
                "hollyland_client": state.hollyland_client or "-",
                "tally": state.tally_status,
                "stats": state.stats,
                "logs": list(state.logs)
            })
            ctype = "application/json"
        else:
            response_body = "Not Found"
            ctype = "text/plain"

        resp = (f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\n"
                f"Content-Length: {len(response_body.encode())}\r\n"
                "Connection: close\r\n\r\n" + response_body)
        writer.write(resp.encode())
        await writer.drain()
    except: pass
    finally: writer.close()

# --- OSEE PROTOCOL (UDP) ---
class OseeProtocol(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport
        state.log(f"OSEE Listener: UDP {OSEE_PORT}", "INFO")
        asyncio.create_task(self.poll_loop())

    def datagram_received(self, data, addr):
        # 1. IP LOCKING: Если подключены, игнорируем чужаков
        if state.osee_ip and state.osee_connected_state:
            if addr[0] != state.osee_ip:
                return

        msg = data.decode('utf-8', errors='ignore')
        
        # 2. ECHO FILTER (Фильтр собственного эха)
        # OSEE никогда не шлет "get", только "res" или "pus"
        if '"type":"get"' in msg or '"type": "get"' in msg:
            return 

        state.stats["osee_rx"] += 1
        state.osee_last_rx_time = time.time()
        
        # Фиксация IP при первом успешном пакете
        if not state.osee_connected_state:
            state.osee_connected_state = True
            state.osee_ip = addr[0]
            state.log(f"OSEE Locked: {addr[0]}", "SUCCESS")

        try:
            # Обработка склеенных JSON пакетов
            parts = msg.replace('}{', '}|{').split('|')
            for part in parts: self.process_json(part)
        except: pass

    def process_json(self, json_str):
        try:
            d = json.loads(json_str)
            raw_val = d.get("value")
            if raw_val is None: raw_val = [] 
            
            if "pgmTally" in d.get("id", ""): self.update_tally(raw_val, True)
            elif "pvwTally" in d.get("id", ""): self.update_tally(raw_val, False)
        except: pass

    def update_tally(self, active_osee_inputs, is_pgm):
        safe_list = []
        try:
            safe_list = [int(x) for x in active_osee_inputs]
        except: pass

        if is_pgm: self.pgm = safe_list
        else: self.pvw = safe_list
        
        pgm_cache = getattr(self, 'pgm', [])
        
        new_s = [0, 0, 0, 0]
        for i in range(1, 5):
            osee_in_id = i 
            in_pgm = osee_in_id in pgm_cache
            
            # ЛОГИКА "RED ONLY" (Только Программа)
            # Preview (Зеленый) полностью игнорируется для стабильности
            status = 1 if in_pgm else 0
            new_s[i-1] = status
        
        state.tally_status = new_s

    async def poll_loop(self):
        pgm = json.dumps({"id": "pgmTally", "type": "get", "value": []}).encode()
        pvw = json.dumps({"id": "pvwTally", "type": "get", "value": []}).encode()
        while True:
            target = state.osee_ip
            if target:
                try:
                    self.transport.sendto(pgm, (target, OSEE_PORT))
                    self.transport.sendto(pvw, (target, OSEE_PORT))
                    state.stats["osee_tx"] += 2
                except: pass
            
            # Broadcast для поиска (если IP потерян или для поддержания)
            if not target or (time.time() % 2 < 0.2):
                try:
                    s = self.transport.get_extra_info('socket')
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    self.transport.sendto(pgm, ('255.255.255.255', OSEE_PORT))
                except: pass
            await asyncio.sleep(0.1)

# --- VMIX TCP HANDLER (Hollyland) ---
async def vmix_tcp_handler(reader, writer):
    # Low Latency (Отключение Nagle)
    sock = writer.get_extra_info('socket')
    if sock:
        try: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except: pass

    addr = writer.get_extra_info('peername')
    state.log(f"Hollyland Connected: {addr[0]}", "SUCCESS")
    state.hollyland_connected = True
    state.hollyland_client = addr[0]
    
    writer.write(b'VERSION OK 27.0.0.91\r\n')
    await writer.drain()

    subscribed = False
    last_sent_str = None
    last_heartbeat = time.time()
    
    try:
        while True:
            try:
                # Читаем быстро, чтобы не блокировать отправку
                data = await asyncio.wait_for(reader.read(1024), timeout=0.05)
                if not data: break
                
                msgs = data.decode().strip().split('\r\n')
                for msg in msgs:
                    if "SUBSCRIBE TALLY" in msg:
                        resp = "SUBSCRIBE OK TALLY Subscribed\r\n" + get_tally_str()
                        writer.write(resp.encode())
                        await writer.drain()
                        state.log("vMix Subscribed", "SUCCESS")
                        subscribed = True
                        last_sent_str = None 
                    elif "TALLY" in msg:
                        writer.write(get_tally_str().encode())
                        await writer.drain()
                    elif "ACTS" in msg:
                        # Отключаем Preview на уровне ACTS команд
                        writer.write(b"ACTS ER No Input\r\n")
                        await writer.drain()

            except asyncio.TimeoutError:
                pass
            except Exception:
                break
            
            # PUSH & HEARTBEAT
            current_str = get_tally_str()
            now = time.time()
            
            should_send = False
            if current_str != last_sent_str:
                should_send = True # Изменение статуса -> Мгновенная отправка
            elif (now - last_heartbeat) > 1.0:
                should_send = True # Heartbeat -> Раз в секунду
            
            if (subscribed or last_sent_str is None) and should_send:
                writer.write(current_str.encode())
                await writer.drain()
                state.stats["hl_tx"] += 1
                last_sent_str = current_str
                last_heartbeat = now

    except Exception as e:
        state.log(f"Error: {e}", "WARNING")
    finally:
        state.hollyland_connected = False
        writer.close()

def get_tally_str():
    # Формат vMix: TALLY OK 1200\r\n
    s = "TALLY OK "
    for i in range(4):
        s += str(state.tally_status[i])
    s += "\r\n"
    return s

async def main():
    loop = asyncio.get_running_loop()
    await asyncio.start_server(http_handler, '0.0.0.0', WEB_PORT)
    await loop.create_datagram_endpoint(lambda: OseeProtocol(), local_addr=('0.0.0.0', OSEE_PORT))
    await asyncio.start_server(vmix_tcp_handler, '0.0.0.0', VMIX_PORT)
    print("=== TALLY BRIDGE v17 (Stable) ===")
    while True: await asyncio.sleep(3600)

HTML_TEMPLATE = """<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>body{background:#111;color:#eee;font-family:sans-serif;padding:10px}.box{display:inline-flex;width:60px;height:60px;background:#333;margin:4px;align-items:center;justify-content:center;font-size:24px;border-radius:6px;border:2px solid #444}.red{background:#e03131;color:#fff}.green{background:#2f9e44;color:#fff}.log{font-family:monospace;font-size:11px;height:250px;overflow-y:auto;background:#000;padding:5px;border:1px solid #333;margin-top:10px}.success{color:#69db7c}.info{color:#4dabf7}.warn{color:#ffc9c9}input{background:#333;color:#fff;border:1px solid #555;padding:5px}</style></head><body><h3>Tally Bridge v17</h3><div>OSEE: <b id="so">..</b> | IP: <span id="io">-</span></div><div>Hollyland: <b id="sh">..</b> | Client: <span id="ih">-</span></div><div id="cm" style="margin:10px 0"></div><div class="log" id="lg"></div><script>setInterval(()=>{fetch('/api/status').then(r=>r.json()).then(d=>{document.getElementById('so').innerHTML=d.osee_connected?'<span style="color:#69db7c">OK</span>':'FAIL';document.getElementById('io').innerText=d.osee_ip||'-';document.getElementById('sh').innerHTML=d.hollyland_connected?'<span style="color:#69db7c">OK</span>':'WAIT';document.getElementById('ih').innerText=d.hollyland_client||'-';let h='';d.tally.forEach((s,i)=>{let c=s==1?'red':(s==2?'green':'');h+=`<div class="box ${c}">${i+1}</div>`});document.getElementById('cm').innerHTML=h;let l='';d.logs.forEach(x=>{let c='info';if(x.includes('SUCCESS')||x.includes('Locked'))c='success';if(x.includes('WARNING')||x.includes('Lost'))c='warn';l+=`<div class="${c}">${x}</div>`});const e=document.getElementById('lg');const s=e.scrollTop+e.clientHeight===e.scrollHeight;e.innerHTML=l;if(!s)e.scrollTop=e.scrollHeight})},100)</script></body></html>"""

if __name__ == "__main__":
    asyncio.run(main())