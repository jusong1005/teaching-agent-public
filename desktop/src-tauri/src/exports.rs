//! 导出位置：界面上「导出 Word / 下载视频」这类链接，在壳里下载到哪、下完怎么告诉老师。
//!
//! 浏览器里下载有浏览器自己的下载栏；WebView2 在无边框窗口里**什么都不显示**，
//! 文件悄悄落进「下载」文件夹——老师点了导出以为没反应，连点几次，得到一堆 `(1)` `(2)`。
//! 所以壳接管下载：
//! - 存到老师设定的「导出位置」，同名不覆盖；
//! - **没有默认位置**：第一次导出时让老师自己选（老师要求别默认存到 C 盘）。
//!   还没选过时这次下载先取消，发 `export-choose-dir` 给前端：前端弹文件夹选择框，选好后重新发起这次下载；
//! - 开始和结束都发事件给前端（`export-started` / `export-finished`），前端弹提示、可一键打开文件夹。
//!
//! 导出位置存在 `<应用配置目录>/desktop-settings.json`，与课程数据无关，重装前端也不丢。

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::Serialize;
use serde_json::{Value, json};
use tauri::webview::DownloadEvent;
use tauri::{AppHandle, Emitter, Manager, Runtime, State, Webview};

const SETTINGS_FILE: &str = "desktop-settings.json";

/// 因为「还没选导出位置」被壳自己取消的下载。WebView2 随后还会发一次 `Finished { success: false }`，
/// 那不是失败——不能再弹「导出失败」（实测会在选择框旁边多弹一条带网址的「导出失败」）。
static WAITING_FOR_DIR: Mutex<Vec<String>> = Mutex::new(Vec::new());

/// 导出位置；`None` = 还没选过（第一次导出时再问）
pub struct ExportDir(pub Mutex<Option<PathBuf>>);

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct ExportEvent {
    url: String,
    path: Option<String>,
    name: Option<String>,
    success: bool,
}

fn settings_path<R: Runtime>(app: &AppHandle<R>) -> Option<PathBuf> {
    app.path().app_config_dir().ok().map(|dir| dir.join(SETTINGS_FILE))
}

/// 壳自己的设置（导出位置 `exportDir`、数据目录 `dataDir`）；文件不在或读不出来时是空对象
pub(crate) fn read_settings<R: Runtime>(app: &AppHandle<R>) -> Value {
    settings_path(app)
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or_else(|| json!({}))
}

/// 启动时读导出位置：保存过且文件夹还在就用它；否则是 `None`，第一次导出时再问老师
pub fn initial_dir<R: Runtime>(app: &AppHandle<R>) -> Option<PathBuf> {
    read_settings(app)
        .get("exportDir")
        .and_then(Value::as_str)
        .map(PathBuf::from)
        .filter(|p| p.is_dir())
}

/// 改壳的一项设置（其余的原样保留）
pub(crate) fn write_setting<R: Runtime>(app: &AppHandle<R>, key: &str, value: &str) -> Result<(), String> {
    let path = settings_path(app).ok_or("找不到应用配置目录")?;
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let mut settings = read_settings(app);
    if !settings.is_object() {
        settings = json!({});    // 文件被改坏了（不是对象）：按空设置重写，免得下标赋值直接崩
    }
    settings[key] = json!(value);
    std::fs::write(&path, serde_json::to_string_pretty(&settings).unwrap_or_default())
        .map_err(|e| e.to_string())
}

/// 删掉壳的一项设置（其余的原样保留）
pub(crate) fn remove_setting<R: Runtime>(app: &AppHandle<R>, key: &str) -> Result<(), String> {
    let path = settings_path(app).ok_or("找不到应用配置目录")?;
    let mut settings = read_settings(app);
    if let Some(map) = settings.as_object_mut() {
        map.remove(key);
    }
    std::fs::write(&path, serde_json::to_string_pretty(&settings).unwrap_or_default())
        .map_err(|e| e.to_string())
}

fn save_dir<R: Runtime>(app: &AppHandle<R>, dir: &Path) -> Result<(), String> {
    write_setting(app, "exportDir", &dir.to_string_lossy())
}

/// 当前导出位置；还没选过时是空字符串
#[tauri::command]
pub fn get_export_dir(state: State<'_, ExportDir>) -> String {
    state
        .0
        .lock()
        .ok()
        .and_then(|p| p.as_ref().map(|p| p.to_string_lossy().into_owned()))
        .unwrap_or_default()
}

/// 改导出位置（设置页的「更改…」选完文件夹后调用）。目录必须已存在。
#[tauri::command]
pub fn set_export_dir<R: Runtime>(app: AppHandle<R>, state: State<'_, ExportDir>, path: String) -> Result<String, String> {
    let dir = PathBuf::from(path.trim());
    if !dir.is_dir() {
        return Err(format!("文件夹不存在：{}", dir.display()));
    }
    save_dir(&app, &dir)?;
    if let Ok(mut slot) = state.0.lock() {
        *slot = Some(dir.clone());
    }
    if let Ok(mut waiting) = WAITING_FOR_DIR.lock() {
        waiting.clear();
    }
    Ok(dir.to_string_lossy().into_owned())
}

/// `第1章 讲义.docx` 已存在就用 `第1章 讲义 (2).docx`……不覆盖老师已有的文件
fn unique_path(dir: &Path, name: &str) -> PathBuf {
    let candidate = dir.join(name);
    if !candidate.exists() {
        return candidate;
    }
    let path = Path::new(name);
    let stem = path.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_else(|| name.into());
    let ext = path.extension().map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default();
    for n in 2..1000 {
        let next = dir.join(format!("{stem} ({n}){ext}"));
        if !next.exists() {
            return next;
        }
    }
    let ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    dir.join(format!("{stem}-{ms}{ext}"))
}

fn is_allowed_download_url<R: Runtime>(app: &AppHandle<R>, url: &tauri::Url) -> bool {
    if url.scheme() != "http" || url.host_str() != Some("127.0.0.1") {
        return false;
    }
    let expected_port = app
        .try_state::<crate::Backend>()
        .and_then(|b| b.plan.lock().ok().and_then(|p| p.as_ref().map(|(_, port)| *port)));
    match (expected_port, url.port()) {
        (Some(exp), Some(got)) => exp == got,
        _ => false,
    }
}

/// 挂在主窗口上的下载处理：仅允许本机后端导出地址，改落盘位置并通知前端
pub fn on_download<R: Runtime>(webview: Webview<R>, event: DownloadEvent<'_>) -> bool {
    match event {
        DownloadEvent::Requested { url, destination } => {
            if !is_allowed_download_url(webview.app_handle(), &url) {
                log::warn!("拦截非本机后端来源的下载请求：{url}");
                return false;
            }
            // WebView2 已经按 Content-Disposition 定好了文件名（中文名也对），只换目录
            let name = destination
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_else(|| "导出文件".into());
            let chosen = webview.app_handle().state::<ExportDir>().0.lock().ok().and_then(|p| p.clone());
            let Some(dir) = chosen else {
                // 还没选过导出位置：先不下，让前端问老师（选好后前端会重新发起这次下载）
                if let Ok(mut waiting) = WAITING_FOR_DIR.lock() {
                    if waiting.len() >= 64 {
                        waiting.remove(0);
                    }
                    waiting.push(url.to_string());
                }
                let _ = webview.emit(
                    "export-choose-dir",
                    ExportEvent { url: url.to_string(), path: None, name: Some(name), success: false },
                );
                return false;
            };
            let _ = std::fs::create_dir_all(&dir);
            let target = unique_path(&dir, &name);
            *destination = target.clone();
            let _ = webview.emit(
                "export-started",
                ExportEvent {
                    url: url.to_string(),
                    path: Some(target.to_string_lossy().into_owned()),
                    name: target.file_name().map(|n| n.to_string_lossy().into_owned()),
                    success: true,
                },
            );
            true
        }
        DownloadEvent::Finished { url, path, success } => {
            // 壳自己取消的（等老师选导出位置），不算失败
            if !success
                && let Ok(mut waiting) = WAITING_FOR_DIR.lock()
                && let Some(i) = waiting.iter().position(|u| u == url.as_str())
            {
                waiting.remove(i);
                return true;
            }
            let _ = webview.emit(
                "export-finished",
                ExportEvent {
                    url: url.to_string(),
                    name: path.as_ref().and_then(|p| p.file_name()).map(|n| n.to_string_lossy().into_owned()),
                    path: path.map(|p| p.to_string_lossy().into_owned()),
                    success,
                },
            );
            true
        }
        _ => true,
    }
}
