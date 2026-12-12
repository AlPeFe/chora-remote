#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! kiku — backend ligero en Rust (Tauri + WebSocket LAN).
//!
//! Sirve la UI en 127.0.0.1:8791 y habla con la app Android por WebSocket
//! usando una sesión persistente con correlación `reqId`.

use std::collections::HashSet;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpStream, UdpSocket};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tiny_http::{Header, Response, Server};
use tungstenite::stream::MaybeTlsStream;
use tungstenite::{connect, Message, WebSocket};

const WEB_PORT: u16 = 8791;
const DISCOVERY_PORT: u16 = 30002;
const MAGIC: &str = "KIKU_DISCOVER";
const LEGACY_MAGIC: &str = "CHORA_REMOTE_DISCOVER";
const SERVICE_TYPE: &str = "_kiku._tcp.local.";
const LEGACY_SERVICE_TYPE: &str = "_chora-remote._tcp.local.";

static REQ_SEQ: AtomicU64 = AtomicU64::new(1);

fn next_req_id() -> String {
    REQ_SEQ.fetch_add(1, Ordering::Relaxed).to_string()
}

fn config_dir() -> PathBuf {
    dirs::home_dir().unwrap_or_default().join(".config/kiku")
}

fn token_path() -> PathBuf {
    config_dir().join("token.json")
}

fn load_token(device: &str) -> Option<String> {
    let raw = std::fs::read_to_string(token_path()).ok()?;
    let map: serde_json::Map<String, Value> = serde_json::from_str(&raw).ok()?;
    map.get(device)?.as_str().map(|s| s.to_string())
}

fn save_token(device: &str, token: &str) {
    let _ = std::fs::create_dir_all(config_dir());
    let mut map: serde_json::Map<String, Value> = std::fs::read_to_string(token_path())
        .ok()
        .and_then(|r| serde_json::from_str(&r).ok())
        .unwrap_or_default();
    map.insert(device.to_string(), json!(token));
    let _ = std::fs::write(
        token_path(),
        serde_json::to_string_pretty(&map).unwrap_or_default(),
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Ok(meta) = std::fs::metadata(token_path()) {
            let mut perms = meta.permissions();
            perms.set_mode(0o600);
            let _ = std::fs::set_permissions(token_path(), perms);
        }
    }
}

fn drop_token(device: &str) {
    let mut map: serde_json::Map<String, Value> = match std::fs::read_to_string(token_path())
        .ok()
        .and_then(|r| serde_json::from_str(&r).ok())
    {
        Some(m) => m,
        None => return,
    };
    if map.remove(device).is_some() {
        let _ = std::fs::write(
            token_path(),
            serde_json::to_string_pretty(&map).unwrap_or_default(),
        );
    }
}

fn save_device(device: &str) {
    let _ = std::fs::create_dir_all(config_dir());
    let _ = std::fs::write(config_dir().join("device"), device);
}

fn current_device() -> String {
    for key in ["KIKU_DEVICE", "CHORA_DEVICE"] {
        if let Ok(d) = std::env::var(key) {
            if !d.is_empty() {
                return d;
            }
        }
    }
    if let Ok(d) = std::fs::read_to_string(config_dir().join("device")) {
        let d = d.trim().to_string();
        if !d.is_empty() {
            return d;
        }
    }
    "127.0.0.1:30001".to_string()
}

/// Descubrimiento: mDNS (`_kiku._tcp`), broadcast UDP y escaneo /24 como respaldo.
fn discover() -> Vec<Value> {
    let mut out = discover_mdns(Duration::from_millis(1500));
    if out.is_empty() {
        out = discover_udp(Duration::from_millis(1200));
    }
    if out.is_empty() {
        out = scan_lan(30001);
    }
    out
}

fn local_ipv4() -> Option<Ipv4Addr> {
    let probe = UdpSocket::bind("0.0.0.0:0").ok()?;
    probe.connect("8.8.8.8:80").ok()?;
    match probe.local_addr().ok()?.ip() {
        IpAddr::V4(v4) => Some(v4),
        _ => None,
    }
}

/// Sin multicast ni broadcast: prueba el puerto en todo el /24 local.
fn scan_lan(port: u16) -> Vec<Value> {
    let Some(ip) = local_ipv4() else { return Vec::new() };
    let o = ip.octets();
    let timeout = Duration::from_millis(150);
    let mut abiertos = Vec::new();
    std::thread::scope(|scope| {
        let mut handles = Vec::new();
        for chunk in (1u8..=254)
            .collect::<Vec<_>>()
            .chunks(16)
            .map(|c| c.to_vec())
            .collect::<Vec<_>>()
        {
            handles.push(scope.spawn(move || {
                let mut hits = Vec::new();
                for host in chunk {
                    let addr = SocketAddr::from(([o[0], o[1], o[2], host], port));
                    if TcpStream::connect_timeout(&addr, timeout).is_ok() {
                        hits.push(addr);
                    }
                }
                hits
            }));
        }
        for h in handles {
            if let Ok(mut hits) = h.join() {
                abiertos.append(&mut hits);
            }
        }
    });

    let mut out = Vec::new();
    for addr in abiertos {
        let dev = format!("{}:{}", addr.ip(), addr.port());
        if let Ok(session) = open_session(&dev) {
            out.push(json!({
                "name": session.device_name,
                "ip": addr.ip().to_string(),
                "port": addr.port(),
                "source": "scan"
            }));
        }
    }
    out
}

fn discover_mdns(timeout: Duration) -> Vec<Value> {
    use mdns_sd::{ServiceDaemon, ServiceEvent};

    let mut found = Vec::new();
    let daemon = match ServiceDaemon::new() {
        Ok(d) => d,
        Err(_) => return found,
    };
    let mut receivers = Vec::new();
    for kind in [SERVICE_TYPE, LEGACY_SERVICE_TYPE] {
        if let Ok(r) = daemon.browse(kind) {
            receivers.push(r);
        }
    }
    let mut seen = HashSet::new();
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline && !receivers.is_empty() {
        for r in &receivers {
            if let Ok(ServiceEvent::ServiceResolved(info)) = r.try_recv() {
                let ip = info
                    .get_addresses()
                    .iter()
                    .find(|a| a.is_ipv4())
                    .map(|a| a.to_string())
                    .unwrap_or_default();
                if ip.is_empty() || !seen.insert((ip.clone(), info.get_port())) {
                    continue;
                }
                let name = info
                    .get_property_val_str("name")
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| {
                        info.get_fullname()
                            .split('.')
                            .next()
                            .unwrap_or("kiku")
                            .to_string()
                    });
                found.push(json!({
                    "name": name, "ip": ip, "port": info.get_port(), "source": "mdns"
                }));
            }
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    let _ = daemon.shutdown();
    found
}

fn discover_udp(timeout: Duration) -> Vec<Value> {
    let mut out = Vec::new();
    let mut seen: HashSet<(String, u16)> = HashSet::new();
    let socket = match UdpSocket::bind("0.0.0.0:0") {
        Ok(s) => s,
        Err(_) => return out,
    };
    let _ = socket.set_broadcast(true);
    for m in [MAGIC, LEGACY_MAGIC] {
        let _ = socket.send_to(m.as_bytes(), ("255.255.255.255", DISCOVERY_PORT));
    }
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        let _ = socket.set_read_timeout(Some(Duration::from_millis(250)));
        let mut buf = [0u8; 512];
        match socket.recv_from(&mut buf) {
            Ok((n, src)) => {
                if let Ok(mut v) = serde_json::from_slice::<Value>(&buf[..n]) {
                    let ip = v
                        .get("ip")
                        .and_then(|x| x.as_str())
                        .map(|s| s.to_string())
                        .unwrap_or_else(|| src.ip().to_string());
                    let port = v.get("port").and_then(|x| x.as_u64()).unwrap_or(30001) as u16;
                    if !seen.insert((ip.clone(), port)) {
                        continue;
                    }
                    if let Some(obj) = v.as_object_mut() {
                        obj.insert("ip".into(), json!(ip));
                        obj.insert("port".into(), json!(port));
                        obj.insert("source".into(), json!("udp"));
                    }
                    out.push(v);
                }
            }
            Err(_) => continue,
        }
    }
    out
}

fn set_timeout(ws: &mut WebSocket<MaybeTlsStream<TcpStream>>, d: Duration) {
    if let MaybeTlsStream::Plain(s) = ws.get_mut() {
        let _ = s.set_read_timeout(Some(d));
    }
}

fn parse_msg(text: &str) -> Option<Value> {
    serde_json::from_str(text).ok()
}

/// Bloque interno de una notificación: `data` es una cadena JSON.
fn body_of(msg: &Value) -> Value {
    msg.get("data")
        .and_then(|d| d.as_str())
        .and_then(|d| serde_json::from_str::<Value>(d).ok())
        .unwrap_or(Value::Null)
}

struct Session {
    ws: WebSocket<MaybeTlsStream<TcpStream>>,
    device: String,
    device_name: String,
    authorized: bool,
    supports_playlists: bool,
}

fn open_session(device: &str) -> Result<Session, String> {
    let (mut ws, _) = connect(format!("ws://{device}")).map_err(|e| format!("conexión: {e}"))?;
    set_timeout(&mut ws, Duration::from_secs(6));

    let mut device_name = device.to_string();
    let mut supports_playlists = true;
    // hello
    if let Ok(Message::Text(t)) = ws.read() {
        if let Some(msg) = parse_msg(&t) {
            let body = body_of(&msg);
            if let Some(name) = body.get("name").and_then(|v| v.as_str()) {
                device_name = name.to_string();
            }
            if let Some(sp) = body.get("supportsPlaylists").and_then(|v| v.as_bool()) {
                supports_playlists = sp;
            }
        }
    }

    // auth con el token guardado
    let mut authorized = false;
    if let Some(token) = load_token(device) {
        let req_id = next_req_id();
        let payload = json!({
            "type": "auth",
            "reqId": req_id,
            "data": json!({"token": token}).to_string()
        });
        ws.send(Message::Text(payload.to_string().into()))
            .map_err(|e| format!("auth: {e}"))?;
        if let Ok(Message::Text(t)) = ws.read() {
            if let Some(msg) = parse_msg(&t) {
                let status = msg.get("status").and_then(|s| s.as_str());
                if status == Some("ok") {
                    authorized = true;
                } else if status == Some("error") {
                    let reason = msg.get("data").and_then(|d| d.as_str()).unwrap_or("");
                    if reason.contains("token") {
                        drop_token(device);
                    }
                    authorized = false;
                }
            }
        }
    }

    Ok(Session {
        ws,
        device: device.to_string(),
        device_name,
        authorized,
        supports_playlists,
    })
}

impl Session {
    /// Descarta las notificaciones acumuladas: sin esto se lee estado viejo.
    fn drain(&mut self) {
        set_timeout(&mut self.ws, Duration::from_millis(20));
        loop {
            match self.ws.read() {
                Ok(_) => continue,
                Err(_) => break,
            }
        }
        set_timeout(&mut self.ws, Duration::from_secs(6));
    }

    fn send_command(&mut self, command: &str, data: &str) -> Result<String, String> {
        if !self.authorized {
            return Err("empareja primero".to_string());
        }
        self.drain();
        let req_id = next_req_id();
        let token = load_token(&self.device).unwrap_or_default();
        let payload = json!({
            "type": "command",
            "reqId": req_id,
            "token": token,
            "data": json!({"command": command, "data": data}).to_string()
        });
        self.ws
            .send(Message::Text(payload.to_string().into()))
            .map_err(|e| format!("envío: {e}"))?;
        Ok(req_id)
    }

    /// Espera la respuesta correlacionada por `reqId` (o por claves esperadas para servidores v1).
    fn wait_for(&mut self, req_id: &str, keys: &[&str], timeout: Duration) -> Option<Value> {
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            match self.ws.read() {
                Ok(Message::Text(t)) => {
                    let Some(msg) = parse_msg(&t) else { continue };
                    let msg_req = msg.get("reqId").and_then(|v| v.as_str()).unwrap_or("");
                    let is_error = msg.get("status").and_then(|s| s.as_str()) == Some("error");

                    if !req_id.is_empty() && msg_req == req_id {
                        if is_error {
                            let err = msg
                                .get("data")
                                .and_then(|d| d.as_str())
                                .unwrap_or("error del dispositivo");
                            return Some(json!({"error": err}));
                        }
                        return Some(body_of(&msg));
                    }

                    // Si el mensaje trae un reqId de otra petición, ignorarlo.
                    if !msg_req.is_empty() && !req_id.is_empty() {
                        continue;
                    }

                    if is_error {
                        let err = msg
                            .get("data")
                            .and_then(|d| d.as_str())
                            .unwrap_or("error del dispositivo");
                        if err.contains("token") || err.contains("no autorizado") {
                            self.authorized = false;
                            drop_token(&self.device);
                        }
                        return Some(json!({"error": err}));
                    }

                    let body = body_of(&msg);
                    if keys.iter().any(|k| body.get(*k).is_some()) {
                        return Some(body);
                    }
                }
                Ok(Message::Close(_)) => {
                    self.authorized = false;
                    break;
                }
                Ok(_) => {}
                Err(_) => break,
            }
        }
        None
    }
}

static SESSION: OnceLock<Mutex<Option<Session>>> = OnceLock::new();
static DEVICE_NAME: OnceLock<Mutex<String>> = OnceLock::new();

fn with_session<T>(f: impl Fn(&mut Session) -> Result<T, String>) -> Result<T, String> {
    let cell = SESSION.get_or_init(|| Mutex::new(None));
    let mut guard = cell.lock().map_err(|_| "lock envenenado".to_string())?;
    if guard.is_none() {
        let s = open_session(&current_device())?;
        remember_name(&s.device_name);
        *guard = Some(s);
    }
    let first = f(guard.as_mut().unwrap());
    if first.is_err() {
        // No reintentar si simplemente falta emparejamiento.
        if first.as_ref().err().map(|e| e.as_str()) == Some("empareja primero") {
            return first;
        }
        *guard = None;
        if let Ok(s) = open_session(&current_device()) {
            remember_name(&s.device_name);
            *guard = Some(s);
            return f(guard.as_mut().unwrap());
        }
    }
    first
}

fn reset_session() {
    if let Some(cell) = SESSION.get() {
        if let Ok(mut g) = cell.lock() {
            *g = None;
        }
    }
}

fn remember_name(name: &str) {
    let cell = DEVICE_NAME.get_or_init(|| Mutex::new(String::new()));
    if let Ok(mut g) = cell.lock() {
        *g = name.to_string();
    }
}

fn known_name() -> String {
    DEVICE_NAME
        .get_or_init(|| Mutex::new(String::new()))
        .lock()
        .map(|g| g.clone())
        .unwrap_or_default()
}

fn state_json() -> Value {
    let device = current_device();
    let res = with_session(|s| {
        if !s.authorized {
            return Ok((false, s.supports_playlists, None));
        }
        let req_id = s.send_command("state", "")?;
        let body = s.wait_for(&req_id, &["currentTrack"], Duration::from_secs(4));
        let sp = body
            .as_ref()
            .and_then(|b| b.get("currentTrack"))
            .and_then(|t| t.get("supportsPlaylists"))
            .and_then(|v| v.as_bool())
            .unwrap_or(s.supports_playlists);
        s.supports_playlists = sp;
        Ok((s.authorized, sp, body))
    });
    match res {
        Ok((authorized, supports_playlists, body)) => json!({
            "connected": true,
            "authorized": authorized,
            "needs_pairing": !authorized,
            "supports_playlists": supports_playlists,
            "device": device,
            "device_name": known_name(),
            "track": body.and_then(|b| b.get("currentTrack").cloned()),
            "last_error": Value::Null
        }),
        Err(e) => {
            let has_token = load_token(&device).is_some();
            json!({
                "connected": false,
                "authorized": false,
                "needs_pairing": !has_token,
                "supports_playlists": false,
                "device": device,
                "device_name": known_name(),
                "track": Value::Null,
                "last_error": e
            })
        }
    }
}

fn run_command(command: &str, data: &str) -> Result<Value, String> {
    let expects_reply = matches!(
        command,
        "createPlaylist"
            | "addToPlaylist"
            | "removeFromPlaylist"
            | "deletePlaylist"
            | "addToQueue"
            | "playNext"
            | "removeFromQueue"
            | "moveQueueItem"
            | "clearQueue"
            | "volume"
    );
    with_session(|s| {
        let req_id = s.send_command(command, data)?;
        if expects_reply {
            let keys: &[&str] = match command {
                "createPlaylist" => &["created", "playlists"],
                "addToPlaylist" | "removeFromPlaylist" => &["updated"],
                "deletePlaylist" => &["deleted"],
                "volume" => &["currentTrack"],
                _ => &["queue"],
            };
            if let Some(body) = s.wait_for(&req_id, keys, Duration::from_secs(8)) {
                if let Some(err) = body.get("error").and_then(|v| v.as_str()) {
                    return Ok(json!({"ok": false, "error": err}));
                }
                return Ok(json!({"ok": true, "data": body}));
            }
        }
        Ok(json!({"ok": true}))
    })
}

fn library(kind: &str, data: &str) -> Value {
    let keys: &[&str] = match kind {
        "getPlaylists" => &["playlists"],
        "getPlaylistSongs" => &["songs"],
        "getAlbums" => &["albums"],
        "getAlbumSongs" => &["songs"],
        "getSongs" => &["songs"],
        "getQueue" => &["queue"],
        "search" => &["songs", "albums"],
        _ => return json!({"error": "kind inválido"}),
    };
    match with_session(|s| {
        let req_id = s.send_command(kind, data)?;
        Ok(s.wait_for(&req_id, keys, Duration::from_secs(12)))
    }) {
        Ok(Some(body)) => body,
        Ok(None) => json!({"error": "sin respuesta"}),
        Err(e) => json!({"error": e}),
    }
}

fn pair(pin: &str) -> Value {
    let device = current_device();
    let mut s = match open_session(&device) {
        Ok(s) => s,
        Err(e) => return json!({"ok": false, "error": e}),
    };
    let req_id = next_req_id();
    let payload = json!({
        "type": "pair",
        "reqId": req_id,
        "data": json!({"pin": pin, "name": hostname()}).to_string()
    });
    if let Err(e) = s.ws.send(Message::Text(payload.to_string().into())) {
        return json!({"ok": false, "error": e.to_string()});
    }
    match s.wait_for(&req_id, &["token"], Duration::from_secs(8)) {
        Some(body) => {
            if let Some(tok) = body.get("token").and_then(|v| v.as_str()) {
                save_token(&device, tok);
                save_device(&device);
                reset_session();
                json!({"ok": true})
            } else {
                json!({
                    "ok": false,
                    "error": body.get("error").and_then(|v| v.as_str()).unwrap_or("PIN incorrecto")
                })
            }
        }
        None => json!({"ok": false, "error": "sin respuesta"}),
    }
}

fn unpair() -> Value {
    let device = current_device();
    if let Some(token) = load_token(&device) {
        let _ = with_session(|s| {
            let payload = json!({"type": "unpair", "token": token});
            let _ = s.ws.send(Message::Text(payload.to_string().into()));
            Ok(())
        });
    }
    drop_token(&device);
    reset_session();
    json!({"ok": true})
}

fn hostname() -> String {
    std::fs::read_to_string("/etc/hostname")
        .map(|s| s.trim().to_string())
        .unwrap_or_else(|_| "PC".into())
}

fn main() {
    // servidor web local (la ventana Tauri carga esta URL)
    std::thread::spawn(|| {
        let server = match Server::http(("127.0.0.1", WEB_PORT)) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("no pude abrir el puerto {WEB_PORT}: {e}");
                return;
            }
        };
        let html = include_str!("../ui/index.html");
        let font_regular: &'static [u8] = include_bytes!("../../fonts/OpenMono-Regular.woff2");
        let font_bold: &'static [u8] = include_bytes!("../../fonts/OpenMono-Bold.woff2");
        let font_cond: &'static [u8] = include_bytes!("../../fonts/OpenMono-CondensedBold.woff2");
        for request in server.incoming_requests() {
            let url = request.url().to_string();
            if let Some(bytes) = match url.as_str() {
                "/fonts/OpenMono-Regular.woff2" => Some(font_regular),
                "/fonts/OpenMono-Bold.woff2" => Some(font_bold),
                "/fonts/OpenMono-CondensedBold.woff2" => Some(font_cond),
                _ => None,
            } {
                let ct = Header::from_bytes(&b"Content-Type"[..], &b"font/woff2"[..]).unwrap();
                let cc = Header::from_bytes(&b"Cache-Control"[..], &b"public, max-age=31536000"[..]).unwrap();
                let _ = request.respond(Response::from_data(bytes).with_header(ct).with_header(cc));
                continue;
            }
            let (body, ctype) = if url.starts_with("/api/state") {
                (state_json().to_string(), "application/json")
            } else if url.starts_with("/api/cmd") {
                let cmd = query_param(&url, "c");
                let data = query_param(&url, "data");
                let out = match run_command(&cmd, &data) {
                    Ok(v) => v,
                    Err(e) => json!({"ok": false, "error": e}),
                };
                (out.to_string(), "application/json")
            } else if url.starts_with("/api/library") {
                let kind = {
                    let k = query_param(&url, "kind");
                    if k.is_empty() { "getSongs".to_string() } else { k }
                };
                let data = query_param(&url, "data");
                (library(&kind, &data).to_string(), "application/json")
            } else if url.starts_with("/api/pair") {
                let pin = query_param(&url, "pin");
                (pair(&pin).to_string(), "application/json")
            } else if url.starts_with("/api/unpair") {
                (unpair().to_string(), "application/json")
            } else if url.starts_with("/api/device") {
                let addr = query_param(&url, "addr");
                if !addr.is_empty() {
                    save_device(&addr);
                }
                reset_session();
                (
                    json!({"ok": !addr.is_empty(), "device": addr}).to_string(),
                    "application/json",
                )
            } else if url.starts_with("/api/discover") {
                (json!({"devices": discover()}).to_string(), "application/json")
            } else {
                (html.to_string(), "text/html; charset=utf-8")
            };
            let header = Header::from_bytes(&b"Content-Type"[..], ctype.as_bytes()).unwrap();
            let _ = request.respond(Response::from_string(body).with_header(header));
        }
    });

    std::thread::sleep(Duration::from_millis(400));

    // modo sin ventana: solo el backend (util para probar por SSH)
    if std::env::var("KIKU_HEADLESS")
        .or_else(|_| std::env::var("CHORA_HEADLESS"))
        .is_ok()
    {
        eprintln!("headless: http://127.0.0.1:{WEB_PORT}");
        loop {
            std::thread::sleep(Duration::from_secs(3600));
        }
    }

    tauri::Builder::default()
        .setup(|app| {
            use tauri::menu::{Menu, MenuItem};
            use tauri::tray::TrayIconBuilder;

            let open = MenuItem::with_id(app, "open", "Abrir kiku", true, None::<&str>)?;
            let prev = MenuItem::with_id(app, "prev", "Anterior", true, None::<&str>)?;
            let play = MenuItem::with_id(app, "play", "Reproducir", true, None::<&str>)?;
            let pause = MenuItem::with_id(app, "pause", "Pausar", true, None::<&str>)?;
            let next = MenuItem::with_id(app, "next", "Siguiente", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "Salir", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &prev, &play, &pause, &next, &quit])?;

            if let Some(icon) = app.default_window_icon().cloned() {
                TrayIconBuilder::with_id("kiku-tray")
                    .icon(icon)
                    .tooltip("kiku")
                    .menu(&menu)
                    .show_menu_on_left_click(true)
                    .on_menu_event(|app, event| {
                        use tauri::Manager;
                        let id = event.id.as_ref().to_string();
                        match id.as_str() {
                            "quit" => app.exit(0),
                            "open" => {
                                if let Some(w) = app.get_webview_window("main") {
                                    let _ = w.show();
                                    let _ = w.unminimize();
                                    let _ = w.set_focus();
                                }
                            }
                            _ => {
                                let command = id.clone();
                                std::thread::spawn(move || {
                                    let _ = run_command(&command, "");
                                });
                            }
                        }
                    })
                    .build(app)?;
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            // cerrar la ventana la oculta: la app sigue viva en la bandeja
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("error arrancando la ventana");
}

fn query_param(url: &str, key: &str) -> String {
    if let Some(q) = url.split('?').nth(1) {
        for part in q.split('&') {
            let mut it = part.splitn(2, '=');
            if it.next().unwrap_or("") == key {
                return urldecode(it.next().unwrap_or(""));
            }
        }
    }
    String::new()
}

fn urldecode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'%' if i + 2 < bytes.len() => {
                let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).unwrap_or("");
                if let Ok(b) = u8::from_str_radix(hex, 16) {
                    out.push(b);
                    i += 3;
                    continue;
                }
                out.push(bytes[i]);
                i += 1;
            }
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).to_string()
}
