import hashlib
import asyncio
import socket
import json
import logging
import time
import os
import re
from collections import deque

# --- КОНФИГУРАЦИЯ ---
VERSION = "v27-rc1"
with open(__file__, "rb") as source:
    BUILD = hashlib.sha256(source.read()).hexdigest()
WEB_PORT = 9090
VMIX_PORT = 8099
OSEE_PORT = 19018
LOG_FILE = "traffic.log"

VMIX_TALLY_LENGTH = 16 
POLL_INTERVAL = 0.02
TIMEOUT = 1.0
AUX_CHANNEL = int(os.getenv("AUX_CHANNEL", "0"))
AUX_ID = os.getenv("AUX_ID", "AUX").strip().upper()
if not 0 <= AUX_CHANNEL <= 16:
    raise ValueError("AUX_CHANNEL must be 0..16")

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
        
        self.clients = {}
        self.fresh = {}
        self.raw = {}
        self.samples = deque(maxlen=40)
        self.changed_at = 0
        self.last_ms = None
        
        self.pgm_list = []
        self.pvw_list = []
        
        self.test_mode = False
        self.test_pgm = 0
        self.test_pvw = 0
        
        self.stats = {"osee_rx": 0, "osee_tx": 0, "hl_tx": 0}
        self.logs = deque(maxlen=50)

    def notify(self):
        self.changed_at = time.monotonic()
        for event in self.clients.values():
            event.set()

    def reset_state(self):
        self.fresh.clear()
        self.raw.clear()
        for writer in list(self.clients):
            writer.close()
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
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) >= 1024*1024:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        with open(LOG_FILE, "a", encoding="utf-8") as f: f.write(line)
    except Exception: logger.debug("Operation failed", exc_info=True)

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
            ui_tally = list(map(int, get_emulator_tally_string().split()[2]))
            response_body = json.dumps({
                "version": VERSION,
                "build": BUILD,
                "slot": os.path.basename(__file__),
                "osee_samples": list(state.samples),
                "stats": state.stats,
                "last_dispatch_ms": state.last_ms,
                "aux_channel": AUX_CHANNEL,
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
                        if k == "mode" and v in ("BRIDGE", "PROXY"): state.mode = v
                        if k == "ip": 
                            new_ip = v.strip()
                            if len(new_ip) > 6: state.real_vmix_ip = new_ip
            
            state.log(f"Config Applied: Mode={state.mode}", "WARNING")
            state.reset_state()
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
            state.notify()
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
    except Exception: logger.debug("Operation failed", exc_info=True)
    finally:
        try: writer.close()
        except Exception: logger.debug("Operation failed", exc_info=True)

# --- OSEE UDP ---
class OseeProtocol(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport
        asyncio.create_task(self.poll_loop())

    def datagram_received(self, data, addr):
        if state.mode != "BRIDGE" or state.osee_ip not in (None, addr[0]):
            return
        try:
            text = data.decode().strip()
            decoder = json.JSONDecoder()
            while text:
                obj, end = decoder.raw_decode(text)
                self.process_json(obj, addr[0])
                text = text[end:].lstrip(" \r\n\t|\x00")
        except (ValueError, RecursionError):
            state.stats["invalid"] = state.stats.get("invalid", 0) + 1

    def process_json(self, obj, ip):
        if not isinstance(obj, dict) or obj.get("type") == "get" or "value" not in obj:
            return
        key = obj.get("id")
        if key not in ("pgmTally", "pvwTally"):
            return
        bus = key[:3]
        value = obj["value"]
        raw = repr(value)[:120]
        if state.raw.get(bus) != raw:
            state.raw[bus] = raw
            state.samples.append([time.strftime("%H:%M:%S"), bus, raw])
        values = value if isinstance(value, list) else [value]
        channels = []
        valid = not values
        for item in values:
            token = str(item).strip().upper()
            if token == AUX_ID:
                ch = AUX_CHANNEL
            elif re.fullmatch("[0-9]{1,3}", token):
                ch = int(token)
            else:
                continue
            if 0 <= ch <= VMIX_TALLY_LENGTH:
                valid = True
                if ch:
                    channels.append(ch)
        if valid:
            if not state.osee_ip:
                state.osee_ip = ip
                state.osee_connected_state = True
                state.log(f"OSEE Found: {ip}")
            state.stats["osee_rx"] += 1
            state.fresh[bus] = time.monotonic()
        elif not state.osee_ip:
            return
        self.update(bus, channels)

    def update(self, bus, channels):
        attr = bus + "_list"
        if getattr(state, attr) != channels:
            setattr(state, attr, channels)
            state.notify()

    def expire(self, now):
        for bus, timestamp in list(state.fresh.items()):
            if now - timestamp >= TIMEOUT:
                del state.fresh[bus]
                self.update(bus, [])
        if not state.fresh and state.osee_ip:
            state.osee_ip = None
            state.osee_connected_state = False
            state.raw.clear()
            state.log("OSEE timeout, searching", "WARNING")

    async def poll_loop(self):
        pgm = json.dumps({"id": "pgmTally", "type": "get", "value": []}).encode()
        pvw = json.dumps({"id": "pvwTally", "type": "get", "value": []}).encode()
        discovery = 0
        while True:
            now = time.monotonic()
            self.expire(now)
            if state.mode == "BRIDGE":
                target = state.osee_ip
                if target or now >= discovery:
                    if not target:
                        discovery = now + 0.2
                    try:
                        for msg in (pgm, pvw):
                            self.transport.sendto(msg, (target or "255.255.255.255", OSEE_PORT))
                            state.stats["osee_tx"] += 1
                    except OSError as exc:
                        logger.warning("OSEE poll: %s", exc)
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
    except Exception: logger.debug("Operation failed", exc_info=True)
    return data_bytes

async def proxy_pipe(reader, writer, direction):
    try:
        while True:
            data = await reader.readline() if direction == "VM->HL" else await reader.read(4096)
            if not data: break
            final_data = data
            if direction == "VM->HL":
                final_data = smart_pad_tally(data)
                if len(final_data) != len(data): log_packet("VM->HL(PAD)", final_data)
                else: log_packet(direction, data)
            else: log_packet(direction, data)
            writer.write(final_data)
            await writer.drain()
    except Exception: logger.debug("Operation failed", exc_info=True)
    finally:
        try: writer.close()
        except Exception: logger.debug("Operation failed", exc_info=True)

async def handle_proxy_mode(client_reader, client_writer):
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
        client_writer.close()
        if remote_writer: remote_writer.close()

# --- EMULATOR (BRIDGE) ---
def get_emulator_tally_string():
    tally = ["0"] * VMIX_TALLY_LENGTH
    for channels, code in (([state.test_pvw] if state.test_mode else state.pvw_list, "2"),
                           ([state.test_pgm] if state.test_mode else state.pgm_list, "1")):
        for ch in channels:
            if 1 <= ch <= VMIX_TALLY_LENGTH:
                tally[ch-1] = code
    return f"TALLY OK {''.join(tally)}\r\n"


async def handle_bridge_mode(reader, writer):
    event = state.clients[writer]
    writer.write(b"VERSION OK 27.0.0.91\r\n")
    await writer.drain()
    pending = asyncio.create_task(reader.readline())
    changed = asyncio.create_task(event.wait())
    subscribed = False
    last = None
    deadline = time.monotonic() + 1
    try:
        while True:
            ready, _ = await asyncio.wait(
                (pending, changed), timeout=max(0, deadline-time.monotonic()) if subscribed else None,
                return_when=asyncio.FIRST_COMPLETED)
            if changed in ready:
                event.clear()
                changed = asyncio.create_task(event.wait())
            if pending in ready:
                line = pending.result()
                if not line or b"QUIT" in line:
                    break
                pending = asyncio.create_task(reader.readline())
                if line.strip() == b"SUBSCRIBE TALLY":
                    subscribed = True
                    last = None
                    writer.write(b"SUBSCRIBE OK TALLY Subscribed\r\n")
                elif b"ACTS" in line:
                    preview = state.test_pvw if state.test_mode else next(iter(state.pvw_list), 0)
                    if preview and b"ACTS InputPreview" in line:
                        writer.write(f"ACTS OK InputPreview {preview} 1\r\n".encode())
                    else:
                        writer.write(b"ACTS ER No Input\r\n")
            current = get_emulator_tally_string()
            now = time.monotonic()
            if subscribed and (last != current or now >= deadline):
                if last and last != current and state.changed_at:
                    state.last_ms = round((now-state.changed_at)*1000, 3)
                writer.write(current.encode())
                state.stats["hl_tx"] += 1
                last = current
                deadline = now + 1
            await asyncio.wait_for(writer.drain(), 2)
    finally:
        pending.cancel()
        changed.cancel()
        await asyncio.gather(pending, changed, return_exceptions=True)


# --- MAIN ---
async def vmix_tcp_dispatcher(reader, writer):
    state.clients[writer] = asyncio.Event()
    state.hollyland_connected = True
    state.hollyland_client = writer.get_extra_info("peername")[0]
    try:
        handler = handle_proxy_mode if state.mode == "PROXY" else handle_bridge_mode
        await handler(reader, writer)
    except (OSError, ValueError) as exc:
        state.log(str(exc), "WARNING")
    finally:
        state.clients.pop(writer, None)
        state.hollyland_connected = bool(state.clients)
        state.hollyland_client = next((w.get_extra_info("peername")[0] for w in state.clients), None)
        writer.close()


async def test_gen():
    while True:
        if state.test_mode:
            state.test_pgm = (state.test_pgm % 4) + 1
            state.test_pvw = (state.test_pgm % 4) + 1
            state.notify()
        await asyncio.sleep(1.0)

async def main():
    loop = asyncio.get_running_loop()
    if not os.path.exists(LOG_FILE):
        with open(LOG_FILE, "w") as f: f.write("--- LOG START ---\n")
    
    await asyncio.start_server(http_handler, '0.0.0.0', WEB_PORT)
    await loop.create_datagram_endpoint(lambda: OseeProtocol(), local_addr=('0.0.0.0', OSEE_PORT), allow_broadcast=True)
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
.box-container{display:flex;flex-wrap:wrap;justify-content:center;gap:5px;margin:20px 0}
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
        <span id="localIp" class="val"></span>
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

<details><summary>OSEE / AUX diagnostics</summary><pre style="white-space:pre-wrap" id="raw"></pre></details>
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
        document.getElementById('raw').textContent = 'Dispatch ms: '+d.last_dispatch_ms+'\\n'+d.osee_samples.map(x=>x.join(' ')).join('\\n');
        const so = document.getElementById('stOsee');
        so.className = d.osee_connected ? "status-badge ok" : "status-badge fail";
        so.innerText = d.osee_connected ? "CONNECTED" : "SEARCHING";

        const sh = document.getElementById('stHolly');
        sh.className = d.hollyland_connected ? "status-badge ok" : "status-badge wait";
        sh.innerText = d.hollyland_connected ? "CONNECTED" : "WAITING";

        // IPs
        document.getElementById("localIp").textContent = location.hostname;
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