//! Lectio 桌面壳。
//!
//! 壳只管壳层的事，不含业务逻辑（业务全在 Python 后端 `backend/`）：
//!
//! 1. **本机服务（sidecar）**：先探 `127.0.0.1:8765/api/health`——已经有一个 Lectio 后端在跑
//!    就直接用它（不重复起，退出时也不杀它）；否则自己起一个，8765 被别的程序占了就换一个空闲端口。
//!    - 安装版：起安装目录里的 `backend/lectio-backend.exe`（PyInstaller 打的目录版），
//!      数据放在安装目录下的 `workspace/`（见 [`data_root`]）；
//!    - 开发时：没有打包好的后端，起 `python backend/server.py`，数据就在仓库里。
//!
//!    8765 上的后端如果是一个**已经不在的壳**起的（上次崩溃留下的），先结束它再起新的，见 job.rs。
//! 2. **端口交接**：窗口创建时注入 `window.__LECTIO_API_BASE__`，前端据此连本机服务。
//! 3. **窗口**：无边框（标题栏由前端自绘，可拖动、带三个窗口按钮）；小屏幕直接最大化；
//!    只开一份，再双击图标就把已经打开的窗口提到前面。
//! 4. **导出**：界面上的导出 / 下载链接存到「导出位置」（第一次导出时老师自己选，可在设置里改），
//!    开始和结束都通知前端（WebView2 在无边框窗口里不显示下载栏，老师会以为没反应）。
//! 5. **收尾**：退出时把自己起的后端连同它的子进程（正在跑的生成任务）一起结束，
//!    避免「关了窗口 Python 还占着端口」。有任务在跑时前端会先问一句：可以藏到托盘让任务接着跑。
//!    壳崩溃、被结束任务时收不到退出事件，由 Job Object 兜底（见 job.rs）。
//! 6. **托盘**：左键点图标显示窗口；右键菜单「显示主窗口 / 退出」。「退出」和点 × 一样经过前端的确认。
//! 7. **数据目录**：设置页可以把数据挪到别处，或者切到另一份已有的数据（见 datadir.rs）。
//!
//! 环境变量（只在开发时有用）：
//! - `LECTIO_PYTHON`：用哪个 Python（默认 `python`）；
//! - `LECTIO_HOME`：源码根目录在哪（默认按编译时的源码位置推出来）。

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::Value;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};

mod datadir;
mod exports;
mod job;
mod updater;

const DEFAULT_PORT: u16 = 8765;
/// `/api/health` 里的 `service` 字段：用它确认对端是不是 Lectio 的后端
const SERVICE: &str = "lectio";
/// 等后端起来的上限。源码运行冷启动一般 2~5 秒；安装版刚装好第一次启动时，
/// 杀毒软件会把 `_internal` 里上千个文件扫一遍，要慢得多，所以给足余量
const STARTUP_TIMEOUT: Duration = Duration::from_secs(60);
/// 安装包里的本机服务：资源目录下的 `backend/lectio-backend(.exe)`（tauri.release.conf.json 把它装在这里）
#[cfg(windows)]
const BUNDLED_BACKEND: [&str; 2] = ["backend", "lectio-backend.exe"];
#[cfg(not(windows))]
const BUNDLED_BACKEND: [&str; 2] = ["backend", "lectio-backend"];
/// 安装版的数据目录名（在安装目录下）
const WORKSPACE: &str = "workspace";
/// 主窗口的标签：单实例回调里按它找窗口
const MAIN_WINDOW: &str = "main";
/// 托盘图标的 id：前端按它改提示文字（有几个任务在跑）
const TRAY: &str = "main";

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

struct Backend {
    /// 壳自己起的后端进程（复用别人的实例时为 None）
    child: Mutex<Option<Child>>,
    /// 本机服务怎么起的、在哪个端口：更改数据目录时要用同一个端口重起（见 datadir.rs）
    plan: Mutex<Option<(Launch, u16)>>,
    /// 当前实例的随机访问令牌（空串仅出现在开发态复用外部手动后端时）
    api_token: String,
    /// 本机服务是否已就绪（供前端挂载时查询，防止错过启动期的 backend-ready 事件）
    ready: AtomicBool,
    /// 本机服务是否启动失败或超时
    failed: AtomicBool,
}

const API_TOKEN_ENV: &str = "LECTIO_API_TOKEN";

/// 使用系统密码学随机源生成 32 字节（64 位十六进制）实例访问令牌。
fn generate_api_token() -> String {
    let mut bytes = [0u8; 32];
    #[cfg(windows)]
    {
        #[link(name = "advapi32")]
        unsafe extern "system" {
            fn SystemFunction036(buf: *mut u8, len: u32) -> u8;
        }
        let ok = unsafe { SystemFunction036(bytes.as_mut_ptr(), bytes.len() as u32) != 0 };
        assert!(ok, "SystemFunction036 随机源不可用");
    }
    #[cfg(not(windows))]
    {
        let mut f = std::fs::File::open("/dev/urandom").expect("/dev/urandom 不可用");
        f.read_exact(&mut bytes).expect("读取系统随机字节失败");
    }
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[tauri::command]
fn backend_status(state: tauri::State<'_, Backend>) -> &'static str {
    if state.ready.load(Ordering::SeqCst) {
        "ready"
    } else if state.failed.load(Ordering::SeqCst) {
        "failed"
    } else {
        "starting"
    }
}

/// 本机服务从哪儿起
#[derive(Clone)]
enum Launch {
    /// 安装版：打包好的 exe，数据在 `root`
    Bundled { exe: PathBuf, root: PathBuf },
    /// 开发时：python 跑 `backend/server.py`，数据在仓库里
    Source { code_root: PathBuf },
}

/// 用最朴素的 HTTP/1.0 探一次 `/api/health`，返回响应全文。
/// 不引入 HTTP 客户端依赖：只在启动时探几次，标准库足够。
fn probe_health(port: u16, connect_timeout: Duration, token: &str) -> Option<String> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, connect_timeout).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(3))).ok()?;
    let auth = if token.is_empty() {
        String::new()
    } else {
        format!("X-Lectio-Token: {token}\r\n")
    };
    let request = format!("GET /api/health?lite=1 HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n{auth}Connection: close\r\n\r\n");
    stream.write_all(request.as_bytes()).ok()?;
    let mut buf = Vec::new();
    stream.take(65536).read_to_end(&mut buf).ok()?;
    Some(String::from_utf8_lossy(&buf).into_owned())
}

/// 这个端口上 Lectio 后端的 `/api/health`；连不上或者不是我们的后端时是 None
fn health(port: u16, token: &str) -> Option<Value> {
    health_with_timeout(port, Duration::from_millis(400), token)
}

fn health_with_timeout(port: u16, connect_timeout: Duration, token: &str) -> Option<Value> {
    let resp = probe_health(port, connect_timeout, token)?;
    let (head, body) = resp.split_once("\r\n\r\n")?;
    if !head.lines().next().is_some_and(|line| line.contains(" 200")) {
        return None;
    }
    let json: Value = serde_json::from_str(body.trim()).ok()?;
    (json.get("service").and_then(Value::as_str) == Some(SERVICE)).then_some(json)
}

fn port_free(port: u16) -> bool {
    TcpListener::bind(("127.0.0.1", port)).is_ok()
}

fn wait_port_free(port: u16, limit: Duration) {
    let deadline = Instant::now() + limit;
    while Instant::now() < deadline && !port_free(port) {
        thread::sleep(Duration::from_millis(100));
    }
}

/// 让系统分配一个空闲端口
fn free_port() -> Option<u16> {
    TcpListener::bind(("127.0.0.1", 0)).ok()?.local_addr().ok().map(|a| a.port())
}

/// Windows 的 canonicalize 会加上 `\\?\` 长路径前缀：Python 认，但部分工具与日志里很难看，去掉
fn plain(path: PathBuf) -> PathBuf {
    let text = path.to_string_lossy();
    match text.strip_prefix(r"\\?\") {
        Some(rest) => PathBuf::from(rest),
        None => path,
    }
}

/// 仓库根目录（开发时用）：环境变量优先，否则从源码位置（desktop/src-tauri 的上两级）推出来
fn code_root() -> PathBuf {
    if let Some(home) = std::env::var_os("LECTIO_HOME") {
        return PathBuf::from(home);
    }
    let raw = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
    raw.canonicalize().map(plain).unwrap_or(raw)
}

/// 这个目录能不能写（建得出来、能写文件）
fn writable(dir: &Path) -> bool {
    if std::fs::create_dir_all(dir).is_err() {
        return false;
    }
    let probe = dir.join(".write-test");
    let ok = std::fs::write(&probe, b"").is_ok();
    let _ = std::fs::remove_file(&probe);
    ok
}

/// 安装版的数据目录：导入的课件、生成的讲义 / 音频 / 视频、中间文件、状态库（含加密后的 Key）都在这里。
///
/// 1. `desktop-settings.json` 里的 `dataDir`（手动指定，比如放到另一块盘）；
/// 2. 安装目录下的 `workspace/`：**装在哪就存在哪**。老师安装时把程序装到 D 盘，
///    几个 G 的视频就不会占 C 盘。卸载时安装器只删它自己装的文件，这个目录会留下；
/// 3. 安装目录不可写时（比如被装进了 Program Files），退到 `%LOCALAPPDATA%\Lectio\workspace`。
///    不放应用数据目录（`%LOCALAPPDATA%\com.lectio.desktop`）：卸载时勾了「删除应用数据」会连课程一起删掉。
fn data_root(app: &AppHandle) -> PathBuf {
    let configured = exports::read_settings(app)
        .get("dataDir")
        .and_then(Value::as_str)
        .map(|s| PathBuf::from(s.trim()))
        .filter(|p| !p.as_os_str().is_empty());
    if let Some(dir) = configured {
        if writable(&dir) {
            return dir;
        }
        log::warn!("设置里的数据目录不可用：{}，改用默认位置", dir.display());
    }
    #[cfg(not(target_os = "macos"))]
    {
        let beside_exe = std::env::current_exe().ok().and_then(|exe| exe.parent().map(|d| d.join(WORKSPACE)));
        if let Some(dir) = beside_exe.filter(|d| writable(d)) {
            return dir;
        }
    }
    let fallback = app
        .path()
        .local_data_dir()
        .map(|d| d.join("Lectio").join(WORKSPACE))
        .unwrap_or_else(|_| PathBuf::from(WORKSPACE));
    let _ = std::fs::create_dir_all(&fallback);
    fallback
}

/// 安装包里有打包好的后端就用它；开发构建才允许回退用 python 起源码
fn launch_plan(app: &AppHandle) -> Result<Launch, String> {
    if let Ok(dir) = app.path().resource_dir() {
        let res_dir = plain(dir);
        let exe = BUNDLED_BACKEND.iter().fold(res_dir.clone(), |path, part| path.join(part));
        if exe.is_file() {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let _ = std::fs::set_permissions(&exe, std::fs::Permissions::from_mode(0o755));
                let ff_dir = res_dir.join("backend").join("_internal").join("imageio_ffmpeg").join("binaries");
                if let Ok(entries) = std::fs::read_dir(ff_dir) {
                    for entry in entries.flatten() {
                        let p = entry.path();
                        if p.is_file() {
                            let _ = std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o755));
                        }
                    }
                }
            }
            return Ok(Launch::Bundled { exe, root: data_root(app) });
        }
    }
    if cfg!(debug_assertions) {
        return Ok(Launch::Source { code_root: code_root() });
    }
    Err("未找到内置后端程序（backend/lectio-backend），请重新安装 Lectio".into())
}

fn spawn_backend(plan: &Launch, port: u16, api_token: &str) -> std::io::Result<Child> {
    let (mut command, cwd, log_dir) = match plan {
        Launch::Bundled { exe, root } => {
            log::info!("启动本机服务：{} serve --port {port}（数据目录 {}）", exe.display(), root.display());
            let mut command = Command::new(exe);
            command.arg("serve").env("LECTIO_ROOT", root);
            (command, root.clone(), root.join(".work"))
        }
        Launch::Source { code_root } => {
            let server = code_root.join("backend").join("server.py");
            let python = std::env::var("LECTIO_PYTHON").unwrap_or_else(|_| "python".into());
            log::info!("启动本机服务：{python} {} --port {port}", server.display());
            let mut command = Command::new(python);
            command.arg(server);
            (command, code_root.clone(), code_root.join(".work"))
        }
    };
    command
        .arg("--port")
        .arg(port.to_string())
        .current_dir(&cwd)
        // 中文路径与中文日志：子进程统一按 UTF-8 输出
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        // 后端在 /api/health 里报回来：下次启动时据此认出崩溃留下的孤儿（见 orphan_pid）
        .env(job::SHELL_PID_ENV, std::process::id().to_string())
        .env(API_TOKEN_ENV, api_token)
        .stdin(Stdio::null());

    // macOS / Linux：PyInstaller 内嵌的 Python 编译期 OpenSSL 证书路径指向构建机目录，
    // 在用户机器上不存在会导致所有模型 API 报 [SSL: CERTIFICATE_VERIFY_FAILED]；优先注入内置 certifi 或系统 cert.pem
    #[cfg(not(windows))]
    if std::env::var_os("SSL_CERT_FILE").is_none() {
        let bundled_ca = match plan {
            Launch::Bundled { exe, .. } => exe
                .parent()
                .map(|d| d.join("_internal").join("certifi").join("cacert.pem"))
                .filter(|p| p.is_file()),
            Launch::Source { .. } => None,
        };
        let sys_ca = ["/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"]
            .into_iter()
            .map(Path::new)
            .find(|p| p.is_file())
            .map(Path::to_path_buf);
        if let Some(ca) = bundled_ca.or(sys_ca) {
            log::info!("注入 SSL 根证书路径：{}", ca.display());
            command.env("SSL_CERT_FILE", ca);
        }
    }

    if cfg!(debug_assertions) && matches!(plan, Launch::Source { .. }) {
        // 开发期：日志直接打在 `tauri dev` 的终端里
        command.stdout(Stdio::inherit()).stderr(Stdio::inherit());
    } else {
        // 发布版没有控制台：日志写到数据目录的 .work/desktop-backend.log。
        // 上一次的留一份：本机服务崩了、老师重开程序之后还看得到当时的报错
        let _ = std::fs::create_dir_all(&log_dir);
        let log_path = log_dir.join("desktop-backend.log");
        let _ = std::fs::rename(&log_path, log_dir.join("desktop-backend.prev.log"));
        let log = {
            let mut opts = std::fs::OpenOptions::new();
            opts.write(true).create(true).truncate(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                opts.mode(0o600);
            }
            opts.open(&log_path)?
        };
        command.stdout(log.try_clone()?).stderr(log);
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    let child = command.spawn()?;
    if job::adopt(&child) {
        log::info!("本机服务（pid {}）已挂进作业对象：壳不管怎么退出，系统都会连带结束它", child.id());
    } else {
        log::warn!("本机服务（pid {}）没能挂进作业对象：正常退出时照旧用 taskkill 收尾", child.id());
    }
    Ok(child)
}

/// 结束一个进程**连同它的子进程**（后端起的生成任务、ffmpeg、LibreOffice）。
/// Windows 上只杀父进程会留下孤儿进程继续占着端口和文件。
fn kill_pid(pid: u32) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let taskkill = std::env::var_os("SystemRoot")
            .map(|r| PathBuf::from(r).join("System32").join("taskkill.exe"))
            .filter(|p| p.is_file())
            .unwrap_or_else(|| PathBuf::from("taskkill"));
        let _ = Command::new(taskkill)
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    #[cfg(not(windows))]
    {
        // spawn_backend 已在独立进程组启动，向负 PGID 发信号可连同孙进程一起结束
        let pgid = format!("-{pid}");
        let _ = Command::new("/bin/kill").args(["-TERM", &pgid]).stdout(Stdio::null()).stderr(Stdio::null()).status();
        thread::sleep(Duration::from_millis(200));
        let _ = Command::new("/bin/kill").args(["-KILL", &pgid]).stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
}

fn kill_tree(child: &mut Child) {
    kill_pid(child.id());
    let _ = child.kill();
    let _ = child.wait();
}

/// 应用内安装更新前先停掉自己起的本机服务并等端口与文件句柄释放，防止 NSIS 覆写 backend/ 时遇到文件占用。
pub(crate) fn stop_backend_for_update(state: &Backend) {
    if let Ok(mut slot) = state.child.lock()
        && let Some(mut child) = slot.take()
    {
        log::info!("准备安装更新，先关闭本机服务（pid {}）", child.id());
        kill_tree(&mut child);
    }
    if let Ok(plan_slot) = state.plan.lock()
        && let Some((_, port)) = plan_slot.as_ref()
    {
        wait_port_free(*port, Duration::from_secs(5));
    }
}

#[tauri::command]
fn prepare_for_update(state: tauri::State<'_, Backend>) {
    stop_backend_for_update(&state);
}

/// 立即确定端口并拉起（或开发态复用）本机服务，**不阻塞等待 Python 冷启动完成**。
/// 安全约束：
/// - 安装版（`Launch::Bundled`）始终由壳自带随机 `api_token` 启动自己的后端，绝不复用未鉴权外部进程，
///   也不依据未经鉴权的 `/api/health` 响应强杀任意 PID；
/// - 开发态（`Launch::Source`）仅允许复用开发者手动起在 8765 的服务（无令牌模式）。
fn start_backend_nonblocking(plan: &Launch, api_token: &str) -> (u16, Option<Child>, bool, String) {
    let port = if port_free(DEFAULT_PORT) {
        DEFAULT_PORT
    } else if matches!(plan, Launch::Source { .. }) && health(DEFAULT_PORT, "").is_some() {
        log::info!("开发态复用已在运行的本机服务：127.0.0.1:{DEFAULT_PORT}");
        return (DEFAULT_PORT, None, true, String::new());
    } else {
        let p = free_port().unwrap_or(DEFAULT_PORT + 1);
        log::info!("端口 {DEFAULT_PORT} 已被占用，改用独立空闲端口 {p} 启动受令牌保护的本机服务");
        p
    };

    match spawn_backend(plan, port, api_token) {
        Ok(child) => (port, Some(child), false, api_token.to_string()),
        Err(e) => {
            log::error!("本机服务启动失败：{e}");
            (port, None, false, api_token.to_string())
        }
    }
}

/// 后台监测刚拉起的本机服务，就绪后第一时间广播 `backend-ready`，异常退出或超时则广播 `backend-failed`。
fn watch_backend_ready(app: AppHandle, port: u16, token: String) {
    let started = Instant::now();
    let probe_timeout = Duration::from_millis(80);
    let poll_gap = Duration::from_millis(50);

    while started.elapsed() < STARTUP_TIMEOUT {
        let tick = Instant::now();
        if health_with_timeout(port, probe_timeout, &token).is_some() {
            let backend = app.state::<Backend>();
            backend.ready.store(true, Ordering::SeqCst);
            log::info!(
                "本机服务就绪：127.0.0.1:{port}（用时 {:.2} 秒）",
                started.elapsed().as_secs_f32()
            );
            let _ = app.emit("backend-ready", port);
            return;
        }
        // 检查子进程是否已提前退出（极短锁持有，绝不阻塞 datadir / 退出流程）
        let exited = {
            let backend = app.state::<Backend>();
            if let Ok(mut slot) = backend.child.lock() {
                if let Some(child) = slot.as_mut() {
                    match child.try_wait() {
                        Ok(Some(status)) => {
                            log::error!("本机服务启动后立即退出（{status}）");
                            *slot = None;
                            Some(format!("本机服务启动失败（退出码 {status}）"))
                        }
                        _ => None,
                    }
                } else {
                    // 子进程已被数据目录迁移或更新流程接管
                    return;
                }
            } else {
                None
            }
        };
        if let Some(reason) = exited {
            let backend = app.state::<Backend>();
            backend.failed.store(true, Ordering::SeqCst);
            let _ = app.emit("backend-failed", reason);
            return;
        }
        if let Some(rest) = poll_gap.checked_sub(tick.elapsed()) {
            thread::sleep(rest);
        }
    }

    log::warn!("等了 {} 秒本机服务仍未就绪，通知前端结束启动等待", STARTUP_TIMEOUT.as_secs());
    let backend = app.state::<Backend>();
    backend.failed.store(true, Ordering::SeqCst);
    let _ = app.emit("backend-failed", "本机服务启动超时");
}

/// 等刚起的本机服务就绪（供数据目录迁移后重启后端使用）。
fn wait_ready(port: u16, child: &mut Child, token: &str) -> bool {
    let started = Instant::now();
    let probe_timeout = Duration::from_millis(80);
    let poll_gap = Duration::from_millis(50);
    while started.elapsed() < STARTUP_TIMEOUT {
        let tick = Instant::now();
        if health_with_timeout(port, probe_timeout, token).is_some() {
            log::info!("本机服务就绪：127.0.0.1:{port}（pid {}，用时 {:.2} 秒）", child.id(), started.elapsed().as_secs_f32());
            return true;
        }
        if let Ok(Some(status)) = child.try_wait() {
            log::error!("本机服务启动后立即退出（{status}）；界面会显示「本机服务未连接」");
            return false;
        }
        if let Some(rest) = poll_gap.checked_sub(tick.elapsed()) {
            thread::sleep(rest);
        }
    }
    log::warn!("等了 {} 秒本机服务仍未就绪，先打开窗口（界面会自己重连）", STARTUP_TIMEOUT.as_secs());
    true
}

fn open_main_window(app: &AppHandle, port: u16, backend_ready: bool, api_token: &str) -> tauri::Result<()> {
    // 页面脚本执行前注入：前端的 API_BASE、实例令牌、运行平台以及后端是否已就绪
    let init = format!(
        "window.__LECTIO_API_BASE__ = \"http://127.0.0.1:{port}\"; window.__LECTIO_API_TOKEN__ = \"{api_token}\"; window.__LECTIO_PLATFORM__ = \"{}\"; window.__LECTIO_BACKEND_READY__ = {};",
        std::env::consts::OS,
        if backend_ready { "true" } else { "false" }
    );
    let builder = WebviewWindowBuilder::new(app, MAIN_WINDOW, WebviewUrl::App("index.html".into()))
        .title("Lectio")
        .inner_size(1440.0, 900.0)
        .min_inner_size(1024.0, 680.0)
        .center()
        .initialization_script(&init)
        // 导出 / 下载：存到「导出位置」，开始与结束通知前端（见 exports.rs）
        .on_download(exports::on_download);
    #[cfg(target_os = "macos")]
    let builder = builder
        // macOS：保留系统原生圆角边框与左上角红绿灯按钮，隐藏原生标题文字并与 44px 顶栏融为一体
        .decorations(true)
        .title_bar_style(tauri::TitleBarStyle::Overlay)
        .hidden_title(true)
        .traffic_light_position(tauri::LogicalPosition::new(15.0, 18.0));
    #[cfg(not(target_os = "macos"))]
    let builder = builder
        // Windows / Linux：标题栏由前端自绘（拖动区 + 右上角最小化 / 最大化 / 关闭）
        .decorations(false);
    let window = builder.build()?;

    // 1366×768 这类小屏：1440×900 放不下，直接最大化
    if let Ok(Some(monitor)) = window.current_monitor() {
        let size = monitor.size().to_logical::<f64>(monitor.scale_factor());
        if size.width < 1500.0 || size.height < 960.0 {
            let _ = window.maximize();
        }
    }
    Ok(())
}

/// 把主窗口拿到前面：托盘图标、托盘菜单、再次双击程序图标都走这里（窗口可能被藏到了托盘）
fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// 托盘菜单「退出」：和点 × 一样走前端的确认（有任务在跑时先问一句），所以先把窗口拿出来。
/// `close()` 会先发 CloseRequested，前端的 onCloseRequested 能拦下
fn quit_from_tray(app: &AppHandle) {
    match app.get_webview_window(MAIN_WINDOW) {
        Some(window) => {
            show_main_window(app);
            let _ = window.close();
        }
        // 窗口还没建好（本机服务还在启动）：没有要确认的，直接退
        None => app.exit(0),
    }
}

fn build_tray(app: &tauri::App) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show, &quit])?;
    let mut tray = TrayIconBuilder::with_id(TRAY)
        .tooltip("Lectio")
        .menu(&menu)
        // Windows 左键直接显示窗口、菜单留给右键；macOS 顶部菜单栏图标按系统习惯左键展开菜单
        .show_menu_on_left_click(cfg!(target_os = "macos"))
        .on_menu_event(|app, event| match event.id().as_ref() {
            "show" => show_main_window(app),
            "quit" => quit_from_tray(app),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if !cfg!(target_os = "macos")
                && let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event
            {
                show_main_window(tray.app_handle());
            }
        });
    if cfg!(target_os = "macos") {
        // macOS 顶部菜单栏使用 44×44 Retina 单色模板图标，自动随系统浅/深色反色
        tray = tray
            .icon(tauri::include_image!("icons/tray-macos-template.png"))
            .icon_as_template(true);
    } else if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        // 只开一份：老师嫌启动慢再双击一次图标，不会多起一个壳和一个后端去抢 8765；
        // 窗口已经打开（或者藏在托盘里）时把它提到前面。必须是第一个注册的插件
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| show_main_window(app)))
        .plugin(tauri_plugin_opener::init())
        // 设置页「导出位置 → 更改…」用的文件夹选择框
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .invoke_handler(tauri::generate_handler![
            exports::get_export_dir,
            exports::set_export_dir,
            datadir::data_dir_info,
            datadir::inspect_data_dir,
            datadir::change_data_dir,
            prepare_for_update,
            backend_status,
            updater::check_app_update,
            updater::download_app_update,
            updater::install_app_update,
            updater::clear_app_update,
        ])
        .plugin(
            tauri_plugin_log::Builder::default()
                .level(log::LevelFilter::Info)
                // 默认记 UTC，比北京时间慢 8 小时，对着老师说的「几点出的错」查日志会对不上
                .timezone_strategy(tauri_plugin_log::TimezoneStrategy::UseLocal)
                .build(),
        )
        .manage(Backend {
            child: Mutex::new(None),
            plan: Mutex::new(None),
            api_token: generate_api_token(),
            ready: AtomicBool::new(false),
            failed: AtomicBool::new(false),
        })
        .manage(updater::PendingUpdate::default())
        .setup(|app| {
            // 托盘建不出来（系统禁用了通知区域）不影响主窗口
            if let Err(e) = build_tray(app) {
                log::warn!("托盘图标创建失败：{e}");
            }
            let export_dir = exports::initial_dir(app.handle());
            match &export_dir {
                Some(dir) => log::info!("导出位置：{}", dir.display()),
                None => log::info!("导出位置：还没选（第一次导出时询问）"),
            }
            app.manage(exports::ExportDir(Mutex::new(export_dir)));

            // ① 毫秒级定端口并异步拉起受令牌保护的后端，绝不阻塞等待 Python 冷启动
            let backend = app.state::<Backend>();
            let plan = match launch_plan(app.handle()) {
                Ok(p) => p,
                Err(msg) => {
                    log::error!("{msg}");
                    backend.failed.store(true, Ordering::SeqCst);
                    let _ = open_main_window(app.handle(), DEFAULT_PORT, false, "");
                    return Ok(());
                }
            };
            let (port, child, already_ready, active_token) = start_backend_nonblocking(&plan, &backend.api_token);
            let has_child = child.is_some();
            if let Some(child) = child
                && let Ok(mut slot) = backend.child.lock()
            {
                *slot = Some(child);
            }
            if let Ok(mut slot) = backend.plan.lock() {
                *slot = Some((plan, port));
            }
            backend.ready.store(already_ready, Ordering::SeqCst);
            backend.failed.store(!already_ready && !has_child, Ordering::SeqCst);

            // ② 立刻创建并显示主窗口，用户双击图标后 < 0.3s 即可看到界面
            if let Err(e) = open_main_window(app.handle(), port, already_ready, &active_token) {
                log::error!("主窗口创建失败：{e}");
                return Err(e.into());
            }

            // ③ 后端若仍在冷启动，由后台线程每 50ms 探活，就绪即推事件给前端无缝切换
            if !already_ready && has_child {
                let handle = app.handle().clone();
                let tok = active_token.clone();
                thread::spawn(move || watch_backend_ready(handle, port, tok));
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("桌面壳初始化失败");

    app.run(|handle, event| {
        #[cfg(target_os = "macos")]
        if let RunEvent::Reopen { .. } = event {
            show_main_window(handle);
        }
        if let RunEvent::Exit = event
            && let Ok(mut slot) = handle.state::<Backend>().child.lock()
            && let Some(mut child) = slot.take()
        {
            log::info!("关闭本机服务（pid {}）", child.id());
            kill_tree(&mut child);
        }
    });
}
