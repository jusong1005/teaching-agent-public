//! 应用内自动更新加固层。
//!
//! 在 `tauri-plugin-updater` 之上解决两个国内/弱网实测痛点：
//! 1. **多源并发竞速检测**：同时向 `gh-proxy.org`、`github.com`、`v6.gh-proxy.com` 发起检测，
//!    谁最先成功响应立即采纳并取消其余请求，单个镜像宕机或代理偶发 504 不会拖慢或阻断检测；
//! 2. **安装包下载镜像兜底**：`latest.json` 中的下载地址默认指向 GitHub，国内无代理环境下直连
//!    `release-assets.githubusercontent.com` 容易超时；下载阶段按 `gh-proxy.org` → `github.com`
//!    → `v6.gh-proxy.com` 自动故障切换，且每个候选源下载完成后均由 `tauri-plugin-updater`
//!    使用内置 Ed25519 公钥完整校验签名，防篡改语义与官方直连完全一致。

use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::ipc::Channel;
use tauri::{AppHandle, State, Url};
use tauri_plugin_updater::{Update, UpdaterExt};

use crate::Backend;

/// 并发检测 `latest.json` 的更新源列表（均为实测直连与系统代理均可稳定访问的 HTTPS 源）
const CHECK_ENDPOINTS: [&str; 3] = [
    "https://gh-proxy.org/https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json",
    "https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json",
    "https://v6.gh-proxy.com/https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json",
];

/// GitHub Release 大文件镜像前缀（按国内直连与代理综合速度排序）
const GITHUB_MIRROR_PRIMARY: &str = "https://gh-proxy.org/";
const GITHUB_MIRROR_BACKUP: &str = "https://v6.gh-proxy.com/";

struct PendingSlot {
    update: Update,
    bytes: Option<Vec<u8>>,
}

#[derive(Default)]
pub struct PendingUpdate(Mutex<Option<PendingSlot>>);

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateInfo {
    pub current_version: String,
    pub version: String,
    pub date: Option<String>,
    pub body: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(tag = "phase", rename_all = "camelCase")]
pub enum DownloadProgressEvent {
    #[serde(rename_all = "camelCase")]
    Started { total_bytes: Option<u64> },
    #[serde(rename_all = "camelCase")]
    Progress { chunk_length: usize, total_bytes: Option<u64> },
    Finished,
}

const OFFICIAL_CHECK_ENDPOINT: &str =
    "https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json";
const ALLOWED_RELEASE_PATH_PREFIX: &str = "/jusong1005/teaching-agent-public/releases/";

/// 根据 `latest.json` 提供的原始安装包地址，构造带国内镜像兜底的下载候选列表。
/// 仅允许官方仓库 HTTPS Release 路径，拒绝任意第三方或非 HTTPS 下载源。
pub fn download_candidates(original: &Url) -> Vec<Url> {
    if original.scheme() == "https"
        && original.host_str() == Some("github.com")
        && original.path().starts_with(ALLOWED_RELEASE_PATH_PREFIX)
    {
        let mut list = Vec::with_capacity(3);
        if let Ok(u) = Url::parse(&format!("{GITHUB_MIRROR_PRIMARY}{original}")) {
            list.push(u);
        }
        list.push(original.clone());
        if let Ok(u) = Url::parse(&format!("{GITHUB_MIRROR_BACKUP}{original}")) {
            list.push(u);
        }
        return list;
    }
    Vec::new()
}

/// 并发探测所有更新源：首个返回有效结果（发现新版或确认已是最新）的源立即胜出。
#[tauri::command]
pub async fn check_app_update(
    app: AppHandle,
    state: State<'_, PendingUpdate>,
    timeout_ms: Option<u64>,
) -> Result<Option<UpdateInfo>, String> {
    let timeout = Duration::from_millis(timeout_ms.unwrap_or(10_000).clamp(4_000, 30_000));
    let (tx, mut rx) =
        tauri::async_runtime::channel::<(String, Result<Option<Update>, String>)>(CHECK_ENDPOINTS.len());
    let mut handles = Vec::with_capacity(CHECK_ENDPOINTS.len());

    for raw_url in CHECK_ENDPOINTS {
        let app_clone = app.clone();
        let tx_clone = tx.clone();
        let raw = raw_url.to_string();
        handles.push(tauri::async_runtime::spawn(async move {
            let parsed = match Url::parse(&raw) {
                Ok(u) => u,
                Err(e) => {
                    let _ = tx_clone.send((raw, Err(e.to_string()))).await;
                    return;
                }
            };
            let outcome = match app_clone.updater_builder().endpoints(vec![parsed]) {
                Ok(builder) => match builder.timeout(timeout).build() {
                    Ok(updater) => updater.check().await.map_err(|e| e.to_string()),
                    Err(e) => Err(e.to_string()),
                },
                Err(e) => Err(e.to_string()),
            };
            let _ = tx_clone.send((raw, outcome)).await;
        }));
    }
    drop(tx);

    let mut errors: Vec<String> = Vec::new();
    let mut saw_mirror_none = false;
    while let Some((src, outcome)) = rx.recv().await {
        match outcome {
            Ok(Some(update)) => {
                if download_candidates(&update.download_url).is_empty() {
                    log::warn!("忽略指向非官方下载源的更新清单（{src} → {}）", update.download_url);
                    errors.push(format!("{src}: 非官方下载地址"));
                    continue;
                }
                for handle in &handles {
                    handle.abort();
                }
                log::info!("更新检测命中（{src}）：发现新版本 v{}", update.version);
                let info = UpdateInfo {
                    current_version: update.current_version.clone(),
                    version: update.version.clone(),
                    date: update
                        .raw_json
                        .get("pub_date")
                        .and_then(|v| v.as_str())
                        .map(ToOwned::to_owned),
                    body: update.body.clone(),
                };
                if let Ok(mut slot) = state.0.lock() {
                    *slot = Some(PendingSlot { update, bytes: None });
                }
                return Ok(Some(info));
            }
            Ok(None) => {
                if src == OFFICIAL_CHECK_ENDPOINT {
                    for handle in &handles {
                        handle.abort();
                    }
                    log::info!("官方更新源确认当前已是最新版本");
                    if let Ok(mut slot) = state.0.lock() {
                        *slot = None;
                    }
                    return Ok(None);
                }
                // 第三方镜像返回“已是最新”时不提前中止官方源，防止缓存滞后或恶意镜像冻结更新
                saw_mirror_none = true;
                log::info!("镜像源（{src}）报告已是最新，继续等待官方源确认");
            }
            Err(err) => {
                log::warn!("更新源探测失败（{src}）：{err}");
                errors.push(format!("{src}: {err}"));
            }
        }
    }

    if saw_mirror_none {
        if let Ok(mut slot) = state.0.lock() {
            *slot = None;
        }
        return Ok(None);
    }

    Err(errors.last().cloned().unwrap_or_else(|| "所有更新源均不可达".into()))
}

/// 下载并校验已检测到的更新包；首个源失败时自动切换下一个候选源重试，校验通过后缓存字节待安装。
#[tauri::command]
pub async fn download_app_update(
    state: State<'_, PendingUpdate>,
    on_event: Channel<DownloadProgressEvent>,
) -> Result<(), String> {
    let base_update = {
        let slot = state.0.lock().map_err(|_| "更新状态锁异常".to_string())?;
        slot.as_ref()
            .map(|entry| entry.update.clone())
            .ok_or_else(|| "没有待下载的更新信息，请先重新检查更新".to_string())?
    };

    let candidates = download_candidates(&base_update.download_url);
    if candidates.is_empty() {
        return Err("拒绝下载非官方仓库来源的更新包".into());
    }
    let mut last_err = String::from("下载失败");

    for (idx, url) in candidates.iter().enumerate() {
        log::info!(
            "开始下载更新包 v{}（候选源 {}/{}：{}）",
            base_update.version,
            idx + 1,
            candidates.len(),
            url
        );
        let mut candidate = base_update.clone();
        candidate.download_url = url.clone();
        let mut started = false;

        let result = candidate
            .download(
                |chunk_length, total_bytes| {
                    if !started {
                        started = true;
                        let _ = on_event.send(DownloadProgressEvent::Started { total_bytes });
                    }
                    let _ = on_event.send(DownloadProgressEvent::Progress {
                        chunk_length,
                        total_bytes,
                    });
                },
                || {},
            )
            .await;

        match result {
            Ok(bytes) => {
                log::info!(
                    "更新包 v{} 下载并签名校验通过（{} 字节，来源 {}）",
                    base_update.version,
                    bytes.len(),
                    url
                );
                let _ = on_event.send(DownloadProgressEvent::Finished);
                if let Ok(mut slot) = state.0.lock() {
                    *slot = Some(PendingSlot {
                        update: base_update,
                        bytes: Some(bytes),
                    });
                }
                return Ok(());
            }
            Err(err) => {
                log::warn!("更新包下载失败（来源 {}）：{}", url, err);
                last_err = err.to_string();
            }
        }
    }

    Err(last_err)
}

/// 停止本机后端并在独立阻塞线程安装已下载校验通过的更新包；
/// macOS 下在主线程直接调 `update.install()` 会在管理员授权弹窗（`run_on_main_thread`）处死锁，
/// 改为 `async` + `spawn_blocking`，替换完成后释放单实例锁并通过 `request_restart()` 平滑重启。
#[tauri::command]
pub async fn install_app_update(
    app: AppHandle,
    backend: State<'_, Backend>,
    state: State<'_, PendingUpdate>,
) -> Result<(), String> {
    let slot = {
        let mut guard = state.0.lock().map_err(|_| "更新状态锁异常".to_string())?;
        guard.take()
    }
    .ok_or_else(|| "没有可安装的更新包，请先重新检查并下载".to_string())?;

    let bytes = match slot.bytes {
        Some(b) => b,
        None => {
            if let Ok(mut guard) = state.0.lock() {
                *guard = Some(slot);
            }
            return Err("更新包尚未下载完成".into());
        }
    };

    crate::stop_backend_for_update(&backend);

    let update = slot.update;
    let (update, bytes, install_res) = tauri::async_runtime::spawn_blocking(move || {
        let res = update.install(&bytes);
        (update, bytes, res)
    })
    .await
    .map_err(|e| format!("更新安装线程异常中止：{e}"))?;

    if let Err(err) = install_res {
        if let Ok(mut guard) = state.0.lock() {
            *guard = Some(PendingSlot {
                update,
                bytes: Some(bytes),
            });
        }
        return Err(err.to_string());
    }

    // Windows 下 NSIS 会在 install() 内拉起安装向导并退出当前进程；
    // macOS 替换 .app 包后先释放 single-instance 套接字再请求事件循环重启，避免新实例启动时被旧锁拦截
    #[cfg(target_os = "macos")]
    {
        log::info!("macOS 更新包替换完成，释放单实例锁并请求重启");
        tauri_plugin_single_instance::destroy(&app);
        app.request_restart();
    }

    #[cfg(not(target_os = "macos"))]
    let _ = app;

    Ok(())
}

/// 释放内存中暂存的更新包状态
#[tauri::command]
pub fn clear_app_update(state: State<'_, PendingUpdate>) {
    if let Ok(mut guard) = state.0.lock() {
        *guard = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn check_endpoints_are_valid_https_urls() {
        assert_eq!(CHECK_ENDPOINTS.len(), 3);
        for raw in CHECK_ENDPOINTS {
            let parsed = Url::parse(raw).expect("endpoint must be a valid URL");
            assert_eq!(parsed.scheme(), "https");
            assert!(raw.ends_with("/latest.json"));
        }
    }

    #[test]
    fn github_download_url_expands_to_mirror_chain() {
        let orig = Url::parse(
            "https://github.com/jusong1005/teaching-agent-public/releases/download/v0.3.6/Lectio_0.3.6_x64-setup.exe",
        )
        .unwrap();
        let candidates = download_candidates(&orig);
        assert_eq!(candidates.len(), 3);
        assert!(candidates[0].as_str().starts_with("https://gh-proxy.org/https://github.com/"));
        assert_eq!(candidates[1], orig);
        assert!(candidates[2].as_str().starts_with("https://v6.gh-proxy.com/https://github.com/"));
    }

    #[test]
    fn non_github_or_http_download_url_is_rejected() {
        let foreign = Url::parse("https://cdn.example.com/Lectio_0.3.6.exe").unwrap();
        assert!(download_candidates(&foreign).is_empty());
        let insecure = Url::parse(
            "http://github.com/jusong1005/teaching-agent-public/releases/download/v0.3.6/Lectio_0.3.6_x64-setup.exe",
        )
        .unwrap();
        assert!(download_candidates(&insecure).is_empty());
    }
}
