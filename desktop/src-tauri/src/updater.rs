//! 应用内自动更新加固层。
//!
//! 在 `tauri-plugin-updater` 之上解决三个国内/代理网络实测痛点：
//! 1. **Gitea 优先的多源并发竞速检测**：同时向 Gitea（直连/系统代理）、`gh-proxy.org`、
//!    `github.com`、`v6.gh-proxy.com` 发起检测，谁最先发现新版本立即采纳并取消其余请求；
//! 2. **Gitea 直连优先的安装包下载与直连/代理双模式兜底**：下载阶段默认优先直连 Gitea
//!    Release（绕过部分本机代理节点对国内/镜像域名触发的 TLS 断连），失败时依次切换
//!    `gh-proxy.org` 直连 → GitHub 系统代理 → Gitea 系统代理 → GitHub 直连 → `v6.gh-proxy.com`
//!    直连；每个候选源下载完成后均由 `tauri-plugin-updater` 使用内置 Ed25519 公钥完整校验签名，
//!    防篡改语义与官方直连完全一致；
//! 3. **独立的下载超时策略**：避免把检查阶段的 10 秒超时继承到大体积安装包（50～75 MB）
//!    下载阶段，下载总超时放宽至 10 分钟，同时配置 15 秒建连超时与 30 秒读超时实现死链快切。

use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::ipc::Channel;
use tauri::{AppHandle, State, Url};
use tauri_plugin_updater::{Update, UpdaterExt};

use crate::Backend;

const GITEA_CHECK_ENDPOINT: &str =
    "https://gitea.com/jusong1005/teaching-agent-public/releases/download/latest/latest.json";
const GH_PROXY_PRIMARY_CHECK_ENDPOINT: &str =
    "https://gh-proxy.org/https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json";
const OFFICIAL_CHECK_ENDPOINT: &str =
    "https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json";
const GH_PROXY_BACKUP_CHECK_ENDPOINT: &str =
    "https://v6.gh-proxy.com/https://github.com/jusong1005/teaching-agent-public/releases/latest/download/latest.json";

/// 并发检测 `latest.json` 的更新源列表（Gitea 优先，GitHub 与国内代理镜像互为兜底）
#[cfg(test)]
const CHECK_ENDPOINTS: [&str; 4] = [
    GITEA_CHECK_ENDPOINT,
    GH_PROXY_PRIMARY_CHECK_ENDPOINT,
    OFFICIAL_CHECK_ENDPOINT,
    GH_PROXY_BACKUP_CHECK_ENDPOINT,
];

/// 检查阶段并发探测计划：`(url, no_proxy)`，同时覆盖无代理直连与系统代理环境
const CHECK_PROBES: [(&str, bool); 6] = [
    (GITEA_CHECK_ENDPOINT, true),
    (GITEA_CHECK_ENDPOINT, false),
    (GH_PROXY_PRIMARY_CHECK_ENDPOINT, true),
    (OFFICIAL_CHECK_ENDPOINT, false),
    (OFFICIAL_CHECK_ENDPOINT, true),
    (GH_PROXY_BACKUP_CHECK_ENDPOINT, true),
];

/// 允许下载的官方仓库 Release 域名与路径前缀
const GITEA_RELEASE_ORIGIN: &str = "https://gitea.com";
const GITHUB_RELEASE_ORIGIN: &str = "https://github.com";
const GITHUB_MIRROR_PRIMARY: &str = "https://gh-proxy.org/";
const GITHUB_MIRROR_BACKUP: &str = "https://v6.gh-proxy.com/";
const ALLOWED_RELEASE_PATH_PREFIX: &str = "/jusong1005/teaching-agent-public/releases/";

/// 大体积安装包下载超时策略（覆盖检查阶段的 10 秒总超时，并保留建连/断流快切）
const DOWNLOAD_TIMEOUT: Duration = Duration::from_secs(600);
const DOWNLOAD_CONNECT_TIMEOUT: Duration = Duration::from_secs(15);
const DOWNLOAD_READ_TIMEOUT: Duration = Duration::from_secs(30);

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

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DownloadAttempt {
    pub url: Url,
    pub no_proxy: bool,
}

/// 根据 `latest.json` 提供的原始安装包地址，构造 Gitea 优先、GitHub 与国内镜像兜底的下载候选列表。
/// 仅允许官方仓库（`gitea.com` / `github.com`）HTTPS Release 路径，拒绝任意第三方或非 HTTPS 下载源。
pub fn download_candidates(original: &Url) -> Vec<Url> {
    if original.scheme() == "https"
        && matches!(original.host_str(), Some("github.com") | Some("gitea.com"))
        && original.path().starts_with(ALLOWED_RELEASE_PATH_PREFIX)
    {
        let path = original.path();
        let gitea_raw = format!("{GITEA_RELEASE_ORIGIN}{path}");
        let github_raw = format!("{GITHUB_RELEASE_ORIGIN}{path}");
        let mut list = Vec::with_capacity(4);
        if let Ok(u) = Url::parse(&gitea_raw) {
            list.push(u);
        }
        if let Ok(u) = Url::parse(&format!("{GITHUB_MIRROR_PRIMARY}{github_raw}")) {
            list.push(u);
        }
        if let Ok(u) = Url::parse(&github_raw) {
            list.push(u);
        }
        if let Ok(u) = Url::parse(&format!("{GITHUB_MIRROR_BACKUP}{github_raw}")) {
            list.push(u);
        }
        return list;
    }
    Vec::new()
}

/// 生成带直连/系统代理切换顺序的完整下载尝试计划。
/// 默认优先 Gitea 直连（绕开本机代理对镜像域名的 TLS 干扰），失败后依次跨源切换并兜底企业/校园纯代理网络。
pub fn download_attempts(original: &Url) -> Vec<DownloadAttempt> {
    let candidates = download_candidates(original);
    if candidates.len() < 4 {
        return candidates
            .into_iter()
            .map(|url| DownloadAttempt {
                url,
                no_proxy: true,
            })
            .collect();
    }
    let gitea = candidates[0].clone();
    let mirror_primary = candidates[1].clone();
    let github = candidates[2].clone();
    let mirror_backup = candidates[3].clone();

    vec![
        DownloadAttempt {
            url: gitea.clone(),
            no_proxy: true,
        },
        DownloadAttempt {
            url: mirror_primary,
            no_proxy: true,
        },
        DownloadAttempt {
            url: github.clone(),
            no_proxy: false,
        },
        DownloadAttempt {
            url: gitea,
            no_proxy: false,
        },
        DownloadAttempt {
            url: github,
            no_proxy: true,
        },
        DownloadAttempt {
            url: mirror_backup,
            no_proxy: true,
        },
    ]
}

fn proxy_mode_label(no_proxy: bool) -> &'static str {
    if no_proxy { "直连" } else { "系统代理" }
}

/// 并发探测所有更新源：首个发现新版本或由官方源确认已是最新时立即胜出。
#[tauri::command]
pub async fn check_app_update(
    app: AppHandle,
    state: State<'_, PendingUpdate>,
    timeout_ms: Option<u64>,
) -> Result<Option<UpdateInfo>, String> {
    let timeout = Duration::from_millis(timeout_ms.unwrap_or(10_000).clamp(4_000, 30_000));
    let (tx, mut rx) = tauri::async_runtime::channel::<(String, bool, Result<Option<Update>, String>)>(
        CHECK_PROBES.len(),
    );
    let mut handles = Vec::with_capacity(CHECK_PROBES.len());
    let mut official_remaining = CHECK_PROBES
        .iter()
        .filter(|(url, _)| *url == OFFICIAL_CHECK_ENDPOINT)
        .count();

    for (raw_url, no_proxy) in CHECK_PROBES {
        let app_clone = app.clone();
        let tx_clone = tx.clone();
        let raw = raw_url.to_string();
        handles.push(tauri::async_runtime::spawn(async move {
            let parsed = match Url::parse(&raw) {
                Ok(u) => u,
                Err(e) => {
                    let _ = tx_clone.send((raw, no_proxy, Err(e.to_string()))).await;
                    return;
                }
            };
            let mut builder = match app_clone.updater_builder().endpoints(vec![parsed]) {
                Ok(b) => b.timeout(timeout).configure_client(|client| {
                    client
                        .connect_timeout(DOWNLOAD_CONNECT_TIMEOUT)
                        .read_timeout(DOWNLOAD_READ_TIMEOUT)
                }),
                Err(e) => {
                    let _ = tx_clone.send((raw, no_proxy, Err(e.to_string()))).await;
                    return;
                }
            };
            if no_proxy {
                builder = builder.no_proxy();
            }
            let outcome = match builder.build() {
                Ok(updater) => updater.check().await.map_err(|e| e.to_string()),
                Err(e) => Err(e.to_string()),
            };
            let _ = tx_clone.send((raw, no_proxy, outcome)).await;
        }));
    }
    drop(tx);

    let mut errors: Vec<String> = Vec::new();
    let mut saw_mirror_none = false;
    while let Some((src, no_proxy, outcome)) = rx.recv().await {
        let mode = proxy_mode_label(no_proxy);
        match outcome {
            Ok(Some(update)) => {
                if download_candidates(&update.download_url).is_empty() {
                    log::warn!(
                        "忽略指向非官方下载源的更新清单（{src} [{mode}] → {}）",
                        update.download_url
                    );
                    errors.push(format!("{src} [{mode}]: 非官方下载地址"));
                    if src == OFFICIAL_CHECK_ENDPOINT {
                        official_remaining = official_remaining.saturating_sub(1);
                    }
                    continue;
                }
                for handle in &handles {
                    handle.abort();
                }
                log::info!("更新检测命中（{src} [{mode}]）：发现新版本 v{}", update.version);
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
                    log::info!("官方更新源确认当前已是最新版本（{mode}）");
                    if let Ok(mut slot) = state.0.lock() {
                        *slot = None;
                    }
                    return Ok(None);
                }
                // 镜像/同步源返回“已是最新”时不提前中止官方源，防止刚发版尚未同步完或缓存滞后冻结更新
                saw_mirror_none = true;
                log::info!("更新源（{src} [{mode}]）报告已是最新，继续等待官方源确认");
                if official_remaining == 0 {
                    for handle in &handles {
                        handle.abort();
                    }
                    if let Ok(mut slot) = state.0.lock() {
                        *slot = None;
                    }
                    return Ok(None);
                }
            }
            Err(err) => {
                log::warn!("更新源探测失败（{src} [{mode}]）：{err}");
                errors.push(format!("{src} [{mode}]: {err}"));
                if src == OFFICIAL_CHECK_ENDPOINT {
                    official_remaining = official_remaining.saturating_sub(1);
                    if saw_mirror_none && official_remaining == 0 {
                        for handle in &handles {
                            handle.abort();
                        }
                        if let Ok(mut slot) = state.0.lock() {
                            *slot = None;
                        }
                        return Ok(None);
                    }
                }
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

/// 下载并校验已检测到的更新包；优先 Gitea 直连，失败时自动切换候选源与代理模式重试，校验通过后缓存字节待安装。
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

    let attempts = download_attempts(&base_update.download_url);
    if attempts.is_empty() {
        return Err("拒绝下载非官方仓库来源的更新包".into());
    }
    let mut last_err = String::from("下载失败");

    for (idx, attempt) in attempts.iter().enumerate() {
        let mode = proxy_mode_label(attempt.no_proxy);
        log::info!(
            "开始下载更新包 v{}（候选源 {}/{} [{}]：{}）",
            base_update.version,
            idx + 1,
            attempts.len(),
            mode,
            attempt.url
        );
        let mut candidate = base_update.clone();
        candidate.download_url = attempt.url.clone();
        candidate.timeout = Some(DOWNLOAD_TIMEOUT);
        candidate.no_proxy = attempt.no_proxy;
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
                    "更新包 v{} 下载并签名校验通过（{} 字节，来源 [{}] {}）",
                    base_update.version,
                    bytes.len(),
                    mode,
                    attempt.url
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
                log::warn!("更新包下载失败（来源 [{}] {}）：{}", mode, attempt.url, err);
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
        assert_eq!(CHECK_ENDPOINTS.len(), 4);
        assert_eq!(CHECK_ENDPOINTS[0], GITEA_CHECK_ENDPOINT);
        for raw in CHECK_ENDPOINTS {
            let parsed = Url::parse(raw).expect("endpoint must be a valid URL");
            assert_eq!(parsed.scheme(), "https");
            assert!(raw.ends_with("/latest.json"));
        }
        for (raw, _) in CHECK_PROBES {
            assert!(CHECK_ENDPOINTS.contains(&raw));
        }
        assert!(DOWNLOAD_TIMEOUT >= Duration::from_secs(300));
    }

    #[test]
    fn github_download_url_expands_to_gitea_first_mirror_chain() {
        let orig = Url::parse(
            "https://github.com/jusong1005/teaching-agent-public/releases/download/v0.3.19/Lectio_0.3.19_x64-setup.exe",
        )
        .unwrap();
        let candidates = download_candidates(&orig);
        assert_eq!(candidates.len(), 4);
        assert_eq!(
            candidates[0].as_str(),
            "https://gitea.com/jusong1005/teaching-agent-public/releases/download/v0.3.19/Lectio_0.3.19_x64-setup.exe"
        );
        assert!(candidates[1].as_str().starts_with("https://gh-proxy.org/https://github.com/"));
        assert_eq!(candidates[2], orig);
        assert!(candidates[3].as_str().starts_with("https://v6.gh-proxy.com/https://github.com/"));
    }

    #[test]
    fn gitea_download_url_expands_to_same_chain() {
        let orig = Url::parse(
            "https://gitea.com/jusong1005/teaching-agent-public/releases/download/v0.3.19/Lectio_0.3.19_x64-setup.exe",
        )
        .unwrap();
        let candidates = download_candidates(&orig);
        assert_eq!(candidates.len(), 4);
        assert_eq!(candidates[0], orig);
        assert!(candidates[1].as_str().starts_with("https://gh-proxy.org/https://github.com/"));
        assert_eq!(
            candidates[2].as_str(),
            "https://github.com/jusong1005/teaching-agent-public/releases/download/v0.3.19/Lectio_0.3.19_x64-setup.exe"
        );
        assert!(candidates[3].as_str().starts_with("https://v6.gh-proxy.com/https://github.com/"));
    }

    #[test]
    fn download_attempts_prioritize_gitea_direct_and_cover_proxy_fallback() {
        let orig = Url::parse(
            "https://github.com/jusong1005/teaching-agent-public/releases/download/v0.3.19/Lectio_0.3.19_x64-setup.exe",
        )
        .unwrap();
        let attempts = download_attempts(&orig);
        assert_eq!(attempts.len(), 6);
        assert_eq!(attempts[0].url.host_str(), Some("gitea.com"));
        assert!(attempts[0].no_proxy);
        assert_eq!(attempts[1].url.host_str(), Some("gh-proxy.org"));
        assert!(attempts[1].no_proxy);
        assert_eq!(attempts[2].url.host_str(), Some("github.com"));
        assert!(!attempts[2].no_proxy);
        assert_eq!(attempts[3].url.host_str(), Some("gitea.com"));
        assert!(!attempts[3].no_proxy);
        assert_eq!(attempts[4].url.host_str(), Some("github.com"));
        assert!(attempts[4].no_proxy);
        assert_eq!(attempts[5].url.host_str(), Some("v6.gh-proxy.com"));
        assert!(attempts[5].no_proxy);
    }

    #[test]
    fn non_official_or_http_download_url_is_rejected() {
        let foreign = Url::parse("https://cdn.example.com/Lectio_0.3.19.exe").unwrap();
        assert!(download_candidates(&foreign).is_empty());
        assert!(download_attempts(&foreign).is_empty());
        let foreign_gitea = Url::parse("https://gitea.com/someone-else/repo/releases/download/v1/a.exe").unwrap();
        assert!(download_candidates(&foreign_gitea).is_empty());
        let insecure = Url::parse(
            "http://gitea.com/jusong1005/teaching-agent-public/releases/download/v0.3.19/Lectio_0.3.19_x64-setup.exe",
        )
        .unwrap();
        assert!(download_candidates(&insecure).is_empty());
    }
}
