import asyncio
import socket
import json
import logging
import time
import os
import re
from collections import deque

# --- КОНФИГУРАЦИЯ ---
VERSION = "v26 (Release)"
WEB_PORT = 9090
VMIX_PORT = 8099
OSEE_PORT = 19018
LOG_FILE = "traffic.log"

VMIX_TALLY_LENGTH = 16 
POLL_INTERVAL = 0.04 # 40ms polling

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("Bridge")

class AppState:
    def __init__(self):
        # Config
        self.mode = "BRIDGE" 
        self.real_vmix_ip = "192.168.88.250"
        
        # State vars
        self.osee_ip = None
        self.osee_connected_state = False
        self.osee_last_rx_time = 0
        
        self.hollyland_connected = False
        self.hollyland_client = None
        self.hollyland_subscribed = False
        
        self.active_writer = None
        
        self.pgm_list = []
        self.pvw_list = []
        
        self.test_mode = False
        self.test_pgm = 0
        self.test_pvw = 0
        
        self.stats = {"osee_rx": 0, "osee_tx": 0, "hl_tx": 0}
        self.logs = deque(maxlen=50)

    def reset_state(self):
        self.osee_ip = None
        self.osee_connected_state = False
        self.hollyland_connected = False
        self.hollyland_subscribed = False
        self.pgm_list = []
        self.pvw_list = []
        self.test_mode = False 
        self.log("State Reset: Connections dropped.", "WARNING")

    def log(self, message, level="INFO"):
        t_str = time.strftime('%H:%M:%S')
        entry = f"{t_str} [{level}] {message}"
        print(entry)
        self.logs.append(entry)

state = AppState()

# --- PACKET LOGGER ---
def log_packet(direction, data):
    try:
        t_str = time.strftime('%Y-%m-%d %H:%M:%S')
        hex_data = " ".join("{:02x}".format(c) for c in data)
        ascii_data = "".join((chr(c) if 32 <= c <= 126 else '.') for c in data)
        line = f"[{t_str}] {direction} | LEN:{len(data)} | HEX: {hex_data} | ASCII: {ascii_data}\n"
        with open(LOG_FILE, "a", encoding="utf-8") as f: f.write(line)
    except: pass

# --- HTTP SERVER ---
async def http_handler(reader, writer):
    try:
        data = await reader.read(4096)
        if not data: return
        req = data.decode().split()
        if len(req) < 2: return
        method, path = req[0], req[1]
        
        response_body = ""
        ctype = "text/html"
        fname = "download"

        if path == "/":
            response_body = HTML_TEMPLATE.replace("{{VERSION}}", VERSION)
        
        elif path == "/api/status":
            now = time.time()
            if state.osee_connected_state and (now - state.osee_last_rx_time > 5.0):
                state.osee_connected_state = False
                state.osee_ip = None 
                state.log("OSEE Connection Lost (Timeout)", "WARNING")

            ui_tally = [0] * 8
            src_pgm = [state.test_pgm] if state.test_mode else state.pgm_list
            src_pvw = [state.test_pvw] if state.test_mode else state.pvw_list
            
            for i in range(8):
                ch = i + 1
                if ch in src_pvw: ui_tally[i] = 2
                if ch in src_pgm: ui_tally[i] = 1

            response_body = json.dumps({
                "version": VERSION,
                "mode": state.mode,
                "real_vmix_ip": state.real_vmix_ip,
                "osee_ip": state.osee_ip,
                "osee_connected": state.osee_connected_state,
                "hollyland_connected": state.hollyland_connected,
                "hollyland_client": state.hollyland_client or "-",
                "logs": list(state.logs),
                "log_size": os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0,
                "tally_ui": ui_tally,
                "test_mode": state.test_mode
            })
            ctype = "application/json"
        
        elif path.startswith("/api/set_config"):
            if "?" in path:
                query = path.split("?")[1]
                for p in query.split("&"):
                    if "=" in p:
                        k, v = p.split("=")
                        if k == "mode": state.mode = v
                        if k == "ip": 
                            new_ip = v.strip()
                            if len(new_ip) > 6: state.real_vmix_ip = new_ip
            
            state.log(f"Config Applied: Mode={state.mode}", "WARNING")
            state.reset_state()
            if state.active_writer:
                try: state.active_writer.close()
                except: pass
                state.active_writer = None
            response_body = "OK"
            ctype = "text/plain"

        elif path == "/api/download_log":
            if os.path.exists(LOG_FILE):
                with open(LOG_FILE, "r") as f: response_body = f.read()
                ctype = "text/plain"
                fname = f"traffic_{int(time.time())}.log"
            else:
                response_body = "No log."
                ctype = "text/plain"
        
        elif path == "/api/clear_log":
            with open(LOG_FILE, "w") as f: f.write("")
            state.log("Log cleared", "INFO")
            response_body = "OK"
            ctype = "text/plain"
        
        elif path == "/api/toggle_test":
            state.test_mode = not state.test_mode
            state.log(f"Test Mode: {state.test_mode}", "WARNING")
            response_body = "OK"
            ctype = "text/plain"

        else:
            response_body = "Not Found"

        headers = [
            f"HTTP/1.1 200 OK",
            f"Content-Type: {ctype}",
            f"Content-Length: {len(response_body.encode('utf-8'))}",
            "Access-Control-Allow-Origin: *",
            "Connection: close"
        ]
        if path == "/api/download_log":
            headers.append(f"Content-Disposition: attachment; filename={fname}")

        resp = "\r\n".join(headers) + "\r\n\r\n" + response_body
        writer.write(resp.encode('utf-8'))
        await writer.drain()
    except: pass
    finally:
        try: writer.close()
        except: pass

# --- OSEE UDP ---
class OseeProtocol(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport
        asyncio.create_task(self.poll_loop())

    def datagram_received(self, data, addr):
        if state.mode != "BRIDGE": return
        msg = data.decode('utf-8', errors='ignore')
        
        if state.osee_ip and state.osee_connected_state:
            if addr[0] != state.osee_ip: return
        if '"type":"get"' in msg or '"type": "get"' in msg: return 

        state.osee_last_rx_time = time.time()
        if not state.osee_connected_state:
            state.osee_connected_state = True
            state.osee_ip = addr[0]
            state.log(f"OSEE Found: {addr[0]}", "SUCCESS")

        try:
            parts = msg.replace('}{', '}|{').split('|')
            for part in parts: self.process_json(part)
        except: pass

    def process_json(self, json_str):
        try:
            d = json.loads(json_str)
            raw_val = d.get("value") or []
            safe_list = [int(x) for x in raw_val]
            if "pgmTally" in d.get("id", ""): state.pgm_list = safe_list
            elif "pvwTally" in d.get("id", ""): state.pvw_list = safe_list
        except: pass

    async def poll_loop(self):
        pgm = json.dumps({"id": "pgmTally", "type": "get", "value": []}).encode()
        pvw = json.dumps({"id": "pvwTally", "type": "get", "value": []}).encode()
        while True:
            if state.mode == "BRIDGE":
                if state.osee_ip:
                    try:
                        self.transport.sendto(pgm, (state.osee_ip, OSEE_PORT))
                        self.transport.sendto(pvw, (state.osee_ip, OSEE_PORT))
                    except: pass
                if not state.osee_ip or (time.time() % 2 < 0.2):
                    try:
                        s = self.transport.get_extra_info('socket')
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        self.transport.sendto(pgm, ('255.255.255.255', OSEE_PORT))
                    except: pass
            await asyncio.sleep(POLL_INTERVAL)

# --- PROXY/SNIFFER ---
def smart_pad_tally(data_bytes):
    try:
        text = data_bytes.decode('utf-8', errors='ignore')
        if "TALLY OK" in text:
            def padder(match):
                prefix = match.group(1)
                digits = match.group(2)
                if len(digits) < VMIX_TALLY_LENGTH:
                    padding = "0" * (VMIX_TALLY_LENGTH - len(digits))
                    return f"{prefix}{digits}{padding}"
                return match.group(0)
            return re.sub(r"(TALLY OK )(\d+)", padder, text).encode('utf-8')
    except: pass
    return data_bytes

async def proxy_pipe(reader, writer, direction):
    try:
        while True:
            data = await reader.read(4096)
            if not data: break
            final_data = data
            if direction == "VM->HL":
                final_data = smart_pad_tally(data)
                if len(final_data) != len(data): log_packet("VM->HL(PAD)", final_data)
                else: log_packet(direction, data)
            else: log_packet(direction, data)
            writer.write(final_data)
            await writer.drain()
    except: pass
    finally:
        try: writer.close()
        except: pass

async def handle_proxy_mode(client_reader, client_writer):
    state.active_writer = client_writer
    state.log("PROXY: Starting...", "INFO")
    remote_reader, remote_writer = None, None
    try:
        remote_reader, remote_writer = await asyncio.open_connection(state.real_vmix_ip, 8099)
        state.log("PROXY: Connected!", "SUCCESS")
        await asyncio.gather(
            proxy_pipe(client_reader, remote_writer, "HL->VM"),
            proxy_pipe(remote_reader, client_writer, "VM->HL")
        )
    except Exception as e:
        state.log(f"PROXY Error: {e}", "warn")
    finally:
        state.active_writer = None
        client_writer.close()
        if remote_writer: remote_writer.close()

# --- EMULATOR (BRIDGE) ---
def get_emulator_tally_string():
    if state.test_mode:
        res = ["0"] * VMIX_TALLY_LENGTH
        if state.test_pgm > 0 and state.test_pgm <= VMIX_TALLY_LENGTH:
            res[state.test_pgm-1] = "1"
        return f"TALLY OK {''.join(res)}\r\n"

    tally = ["0"] * VMIX_TALLY_LENGTH
    for ch in state.pvw_list:
        if 1 <= ch <= VMIX_TALLY_LENGTH: tally[ch-1] = "2"
    for ch in state.pgm_list:
        if 1 <= ch <= VMIX_TALLY_LENGTH: tally[ch-1] = "1"
    return f"TALLY OK {''.join(tally)}\r\n"

async def handle_bridge_mode(reader, writer):
    state.active_writer = writer
    sock = writer.get_extra_info('socket')
    if sock:
        try: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except: pass

    addr = writer.get_extra_info('peername')
    state.log(f"BRIDGE: Hollyland {addr[0]}", "SUCCESS")
    state.hollyland_connected = True
    
    writer.write(b'VERSION OK 27.0.0.91\r\n')
    await writer.drain()

    last_sent_str = None
    last_heartbeat = time.time()
    
    try:
        while True:
            try:
                line_bytes = await asyncio.wait_for(reader.readline(), timeout=0.1)
                if not line_bytes: break
                line = line_bytes.decode().strip()
                if not line: continue

                if "SUBSCRIBE TALLY" in line:
                    state.hollyland_subscribed = True
                    curr = get_emulator_tally_string()
                    resp = f"SUBSCRIBE OK TALLY Subscribed\r\n{curr}"
                    writer.write(resp.encode())
                    await writer.drain()
                    last_sent_str = curr
                    
                elif "ACTS InputPreview" in line:
                    found = False
                    if state.test_mode:
                         if state.test_pvw > 0:
                             resp = f"ACTS OK InputPreview {state.test_pvw} 1\r\n"
                             writer.write(resp.encode())
                             found = True
                    else:
                        if state.pvw_list:
                            pvw_ch = state.pvw_list[0]
                            resp = f"ACTS OK InputPreview {pvw_ch} 1\r\n"
                            writer.write(resp.encode())
                            found = True
                    if not found: writer.write(b"ACTS ER No Input\r\n")
                elif "ACTS" in line: writer.write(b"ACTS ER No Input\r\n")
                elif "QUIT" in line: break

            except asyncio.TimeoutError: pass
            
            if state.hollyland_subscribed:
                current_str = get_emulator_tally_string()
                now = time.time()
                if (current_str != last_sent_str) or ((now - last_heartbeat) > 1.0):
                    writer.write(current_str.encode())
                    await writer.drain()
                    last_sent_str = current_str
                    last_heartbeat = now
    except: pass
    finally:
        state.hollyland_connected = False
        state.hollyland_subscribed = False
        state.active_writer = None
        writer.close()

# --- MAIN ---
async def vmix_tcp_dispatcher(reader, writer):
    if state.mode == "PROXY": await handle_proxy_mode(reader, writer)
    else: await handle_bridge_mode(reader, writer)

async def test_gen():
    while True:
        if state.test_mode:
            state.test_pgm = (state.test_pgm % 4) + 1
            state.test_pvw = (state.test_pgm % 4) + 1
        await asyncio.sleep(1.0)

async def main():
    loop = asyncio.get_running_loop()
    if not os.path.exists(LOG_FILE):
        with open(LOG_FILE, "w") as f: f.write("--- LOG START ---\n")
    
    await asyncio.start_server(http_handler, '0.0.0.0', WEB_PORT)
    await loop.create_datagram_endpoint(lambda: OseeProtocol(), local_addr=('0.0.0.0', OSEE_PORT))
    await asyncio.start_server(vmix_tcp_dispatcher, '0.0.0.0', VMIX_PORT)
    asyncio.create_task(test_gen())
    print(f"=== TALLY BRIDGE {VERSION} STARTED ===")
    while True: await asyncio.sleep(3600)

HTML_TEMPLATE = """<!DOCTYPE html>
<html><head><title>Tally Bridge</title><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{background:#111;color:#eee;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:20px;max-width:500px;margin:0 auto}
.card{background:#222;padding:20px;border-radius:12px;box-shadow:0 4px 15px rgba(0,0,0,0.5);margin-bottom:15px;border:1px solid #333}
h1{margin:0;font-size:24px;text-align:center;letter-spacing:1px;color:#fff}
.sub{text-align:center;font-size:11px;color:#777;margin-bottom:10px;text-transform:uppercase}
.desc{text-align:center;font-size:13px;color:#aaa;margin-bottom:20px;line-height:1.4}
.row{display:flex;justify-content:space-between;margin:8px 0;align-items:center;font-size:14px}
.val{font-family:monospace;color:#4dabf7;font-weight:bold}
.static-val{font-family:monospace;color:#aaa}
.status-badge{padding:4px 8px;border-radius:4px;font-size:12px;font-weight:bold;min-width:60px;text-align:center}
.ok{background:#2f9e44;color:#fff}.fail{background:#e03131;color:#fff}.wait{background:#f59f00;color:#fff}
.box-container{display:flex;justify-content:center;gap:5px;margin:20px 0}
.box{width:40px;height:40px;background:#333;display:flex;align-items:center;justify-content:center;border-radius:4px;border:1px solid #444;font-weight:bold;font-size:18px}
.red{background:#e03131;color:#fff;border-color:#ff8787;box-shadow:0 0 10px rgba(224,49,49,0.6)}
.green{background:#2f9e44;color:#fff}
details{background:#1a1a1a;border:1px solid #333;border-radius:6px;padding:10px;margin-top:15px}
summary{cursor:pointer;font-size:13px;color:#aaa;outline:none}
input,select{background:#333;color:#fff;border:1px solid #555;padding:6px;border-radius:4px;width:100%;box-sizing:border-box;margin-top:5px}
button{background:#444;color:#fff;border:1px solid #555;padding:8px 16px;border-radius:4px;cursor:pointer;font-size:13px;width:100%}
button.active{background:#e03131}
.log-win{height:150px;overflow-y:auto;background:#000;border:1px solid #333;font-size:10px;padding:8px;font-family:monospace;color:#ccc;border-radius:6px}
</style></head><body>

<div class="card">
    <h1>TALLY BRIDGE</h1>
    <div class="sub">by Live Stream Lab</div>
    <div class="desc">
        Bridge for synchronizing Tally between OSEE GoStream and Hollyland Wireless Tally.
    </div>

    <div class="row">
        <span>OSEE Status:</span>
        <span id="stOsee" class="status-badge fail">WAIT</span>
    </div>
    <div class="row">
        <span>Hollyland Status:</span>
        <span id="stHolly" class="status-badge fail">WAIT</span>
    </div>

    <hr style="border-color:#333;margin:15px 0">

    <div class="row">
        <span>OSEE GoStream DHCP address:</span>
        <span id="oseeIp" class="val">Scanning...</span>
    </div>
    <div class="row">
        <span>Set HOLLYLAND Switcher IP address to:</span>
        <span class="val">192.168.88.9</span>
    </div>

    <div id="tallyBoxes" class="box-container"></div>

    <div style="margin-top:10px">
        <button id="btnTest" onclick="toggleTest()">Test Mode: OFF</button>
    </div>

    <details>
        <summary>Advanced Settings (Proxy/Sniffer)</summary>
        <div style="margin-top:10px;font-size:12px;color:#888">
            Use Proxy mode to sniff traffic between a real vMix and Hollyland for debugging.
        </div>
        <div style="margin-top:10px">
            <label style="font-size:12px">Operation Mode:</label>
            <select id="newMode">
                <option value="BRIDGE">BRIDGE (Emulator)</option>
                <option value="PROXY">PROXY (Sniffer)</option>
            </select>
        </div>
        <div style="margin-top:10px">
            <label style="font-size:12px">Real vMix IP (for Proxy):</label>
            <input type="text" id="newIp" placeholder="e.g. 192.168.88.250">
        </div>
        <div style="margin-top:10px">
            <button onclick="saveCfg()">APPLY & RESET CONNECTION</button>
        </div>
        <div style="margin-top:10px;display:flex;gap:5px">
             <button onclick="fetch('/api/clear_log')">Clear Log</button>
             <a href="/api/download_log" target="_blank" style="width:100%"><button>Download Log</button></a>
        </div>
    </details>
</div>

<div class="log-win" id="lg"></div>

<script>
function saveCfg(){
    const m = document.getElementById('newMode').value;
    const i = document.getElementById('newIp').value;
    fetch(`/api/set_config?mode=${m}&ip=${i}`).then(()=>setTimeout(update,500));
}
function toggleTest(){ fetch('/api/toggle_test').then(()=>update()); }

function update(){
    fetch('/api/status').then(r=>r.json()).then(d=>{
        // Status Indicators
        const so = document.getElementById('stOsee');
        so.className = d.osee_connected ? "status-badge ok" : "status-badge fail";
        so.innerText = d.osee_connected ? "CONNECTED" : "SEARCHING";

        const sh = document.getElementById('stHolly');
        sh.className = d.hollyland_connected ? "status-badge ok" : "status-badge wait";
        sh.innerText = d.hollyland_connected ? "CONNECTED" : "WAITING";

        // IPs
        document.getElementById('oseeIp').innerText = d.osee_ip || "Scanning...";
        
        // Advanced Fields Sync
        if(document.activeElement.id !== 'newIp') document.getElementById('newIp').value = d.real_vmix_ip;
        if(document.activeElement.id !== 'newMode') document.getElementById('newMode').value = d.mode;

        // Test Button
        const btn = document.getElementById('btnTest');
        btn.innerText = d.test_mode ? "Test Mode: ON (Running)" : "Test Mode: OFF";
        btn.className = d.test_mode ? "active" : "";

        // Tally Boxes
        let h = "";
        d.tally_ui.forEach((s,i)=>{
            let c = s==1 ? 'red' : (s==2 ? 'green' : '');
            h += `<div class="box ${c}">${i+1}</div>`;
        });
        document.getElementById('tallyBoxes').innerHTML = h;

        // Log
        const lg = document.getElementById('lg');
        const isBottom = lg.scrollTop + lg.clientHeight >= lg.scrollHeight - 30;
        lg.innerText = d.logs.join('\\n');
        if(isBottom) lg.scrollTop = lg.scrollHeight;
    });
}
setInterval(update, 500);
update();
</script>
</body></html>
"""

if __name__ == "__main__":
    asyncio.run(main())