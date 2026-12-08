//! 设置页「数据目录 → 更改…」：把数据挪到别处（比如 C 盘快满了，挪到 D 盘），或者切到另一份已有的数据。
//!
//! 只有安装版、而且本机服务是这个壳自己起的才能改：开发时数据就在仓库里；复用别人起的本机服务时，
//! 壳停不了它，也换不了它的目录。
//!
//! 换的过程（`change_data_dir`）：
//! 1. 停掉本机服务（连同正在跑的子进程），等端口和文件句柄放开。有任务在跑时前端不让走到这一步；
//! 2. 新位置是空文件夹 → 把 `data/ output/ .work/ .state/` 搬过去：同一块盘直接改名（瞬间完成），
//!    跨盘先整份复制、全部成功才删老的，中途失败就删掉复制了一半的，老数据原样不动；
//!    新位置已经是一份数据（有 `.state/agent.db`）→ 不搬，直接切过去，当前数据留在原处；
//! 3. 把新位置记进 `desktop-settings.json` 的 `dataDir`（下次启动也用它，见 `data_root`）；
//! 4. 在**同一个端口**重新起本机服务（前端的地址不用变，整页重载即可）。本机服务在新位置一起来就退出时，
//!    把数据搬回去、`dataDir` 改回原值，在老目录重起：不然设置已经指着新位置，下次打开程序还是起不来。
//!
//! 产物里记的是绝对路径（渲染图、课件、任务日志），搬家后由后端按新位置换算（`paths.relocate`）。

use std::fs;
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};
use std::process::Child;
use std::time::Duration;

use serde::Serialize;
use serde_json::Value;
use tauri::{AppHandle, Manager, State};

use crate::{Backend, Launch, exports, kill_tree, plain, spawn_backend, wait_port_free, wait_ready, writable};

/// 数据目录里的四个顶层目录（与后端 `paths.WORKSPACE_DIRS` 一致）。只搬这四个：
/// 数据目录可能被手动指到了一个还装着别的东西的文件夹，不能把整个文件夹端走
const ENTRIES: [&str; 4] = ["data", "output", ".work", ".state"];
/// 有它就是一份已有的数据（状态库：服务商、加密后的 Key、任务记录）
const STATE_DB: [&str; 2] = [".state", "agent.db"];
/// 跨盘复制前，目标盘除了要装下的数据还得剩这么多（系统和别的程序也要用）
const SPARE_BYTES: u64 = 512 * 1024 * 1024;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DataDirInfo {
    path: String,
    changeable: bool,
}

#[derive(Serialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    /// 新位置是空文件夹：把现有数据搬过去
    Move,
    /// 新位置已经是一份数据：直接切过去，当前数据留在原处
    Switch,
}

#[derive(Serialize, Debug)]
#[serde(rename_all = "camelCase")]
pub struct DataDirPlan {
    path: String,
    mode: Mode,
    /// 要搬的数据有多大；切过去时是 0
    bytes: u64,
}

/// 现在的数据目录与能不能改
#[tauri::command]
pub fn data_dir_info(state: State<'_, Backend>) -> DataDirInfo {
    let plan = state.plan.lock().ok().and_then(|p| p.clone());
    let owned = state.child.lock().map(|c| c.is_some()).unwrap_or(false);
    match plan {
        Some((Launch::Bundled { root, .. }, _)) => DataDirInfo { path: root.to_string_lossy().into_owned(), changeable: owned },
        Some((Launch::Source { code_root }, _)) => DataDirInfo {
            path: code_root.to_string_lossy().into_owned(),
            changeable: false,
        },
        None => DataDirInfo { path: String::new(), changeable: false },
    }
}

/// 选好新位置后先看一眼：能不能用、是搬还是切、要搬多少。不动任何文件
#[tauri::command]
pub fn inspect_data_dir(state: State<'_, Backend>, path: String) -> Result<DataDirPlan, String> {
    let (_, root, _) = owned_bundled(&state)?;
    inspect(Path::new(path.trim()), &root)
}

/// 换数据目录（见模块说明）。搬数据可能要几分钟，放到阻塞线程里做，不卡窗口
#[tauri::command]
pub async fn change_data_dir(app: AppHandle, path: String) -> Result<String, String> {
    let target = PathBuf::from(path.trim());
    tauri::async_runtime::spawn_blocking(move || change(&app, &target))
        .await
        .map_err(|e| format!("更改数据目录时出错：{e}"))?
}

/// 安装版、本机服务是自己起的：返回 (exe, 现在的数据目录, 端口)
fn owned_bundled(state: &State<'_, Backend>) -> Result<(PathBuf, PathBuf, u16), String> {
    let plan = state.plan.lock().ok().and_then(|p| p.clone());
    let Some((Launch::Bundled { exe, root }, port)) = plan else {
        return Err("开发版的数据在仓库里，不能在这里更改".into());
    };
    if !state.child.lock().map(|c| c.is_some()).unwrap_or(false) {
        return Err("本机服务不是这个窗口启动的，请关闭所有 Lectio 窗口后重新打开，再更改".into());
    }
    Ok((exe, root, port))
}

fn normalize(path: &Path) -> PathBuf {
    path.canonicalize().map(plain).unwrap_or_else(|_| path.to_path_buf())
}

/// Windows 路径不分大小写：按小写逐段比
fn lower_parts(path: &Path) -> Vec<String> {
    path.components().map(|c| c.as_os_str().to_string_lossy().to_lowercase()).collect()
}

/// `inner` 在 `outer` 里面（或者就是它）
fn is_within(inner: &Path, outer: &Path) -> bool {
    let (inner, outer) = (lower_parts(inner), lower_parts(outer));
    inner.len() >= outer.len() && inner[..outer.len()] == outer[..]
}

/// 盘符（`C:`）或网络共享；拿不到时是空串
fn volume(path: &Path) -> String {
    match path.components().next() {
        Some(Component::Prefix(prefix)) => prefix.as_os_str().to_string_lossy().to_lowercase(),
        _ => String::new(),
    }
}

fn inspect(target: &Path, root: &Path) -> Result<DataDirPlan, String> {
    if !target.is_absolute() || !target.is_dir() {
        return Err(format!("文件夹不存在：{}", target.display()));
    }
    let target = normalize(target);
    let root = normalize(root);
    let shown = target.to_string_lossy().into_owned();
    if is_within(&target, &root) {
        return Err(if lower_parts(&target) == lower_parts(&root) {
            "这就是现在的数据目录".into()
        } else {
            "新位置不能放在现在的数据目录里面".into()
        });
    }
    if is_within(&root, &target) {
        return Err("新位置不能是现在数据目录的上级文件夹，请在里面新建一个空文件夹".into());
    }
    if STATE_DB.iter().fold(target.clone(), |p, part| p.join(part)).is_file() {
        return Ok(DataDirPlan { path: shown, mode: Mode::Switch, bytes: 0 });
    }
    let mut listing = fs::read_dir(&target).map_err(|e| format!("读不了这个文件夹：{e}"))?;
    if listing.next().is_some() {
        return Err("请选择一个空文件夹，或者已有的 Lectio 数据目录".into());
    }
    if !writable(&target) {
        return Err("这个文件夹不能写入，请换一个位置".into());
    }
    let bytes: u64 = ENTRIES.iter().map(|name| tree_size(&root.join(name))).sum();
    if volume(&target) != volume(&root)
        && let Some(free) = free_bytes(&target)
        && free < bytes + SPARE_BYTES
    {
        return Err(format!("目标位置空间不够：要搬 {}，只剩 {}", human(bytes), human(free)));
    }
    Ok(DataDirPlan { path: shown, mode: Mode::Move, bytes })
}

fn change(app: &AppHandle, target: &Path) -> Result<String, String> {
    let state = app.state::<Backend>();
    let (exe, root, port) = owned_bundled(&state)?;
    let plan = inspect(target, &root)?;
    let target = PathBuf::from(&plan.path);
    // 改之前的 dataDir：新位置上本机服务起不来时原样写回去（原来没有这一项就删掉）
    let previous = exports::read_settings(app).get("dataDir").and_then(Value::as_str).map(str::to_owned);

    // ① 停掉本机服务：它开着状态库，Windows 上开着的文件搬不动
    let Some(mut child) = state.child.lock().map_err(|_| "本机服务状态不可用")?.take() else {
        return Err("本机服务不是这个窗口启动的".into());
    };
    log::info!("更改数据目录（{:?}）：{} → {}", plan.mode, root.display(), target.display());
    kill_tree(&mut child);
    wait_port_free(port, Duration::from_secs(10));

    // ② 搬（或者直接切），③ 记下新位置；任何一步失败都退回老目录
    let mut outcome = match plan.mode {
        Mode::Switch => Ok(()),
        Mode::Move => move_entries(&root, &target),
    }
    .and_then(|()| {
        exports::write_setting(app, "dataDir", &target.to_string_lossy()).map_err(|e| {
            if plan.mode == Mode::Move
                && let Err(back) = move_entries(&target, &root)
            {
                log::error!("新位置记不下来，数据也没能搬回去：{back}");
            }
            format!("新位置记不下来：{e}")
        })
    });
    let mut new_root = if outcome.is_ok() { target.clone() } else { root.clone() };

    // ④ 同一个端口重新起本机服务：前端的地址与令牌不变，整页重载就能接着用
    let mut started = start_at(&exe, &new_root, port, &state.api_token);
    if started.is_none() && outcome.is_ok() {
        // 本机服务在新位置一起来就退出（2026-11-16 实测：打包版没开 UTF-8 模式时，路径里有 ✅ 就是这样）。
        // 先搬数据再改设置：搬不回去时数据和设置都还指着新位置，至少是一致的
        log::error!("本机服务在新位置起不来，退回 {}", root.display());
        let back = match plan.mode {
            Mode::Switch => Ok(()),
            Mode::Move => move_entries(&target, &root),
        }
        .and_then(|()| match &previous {
            Some(value) => exports::write_setting(app, "dataDir", value),
            None => exports::remove_setting(app, "dataDir"),
        });
        outcome = Err(match back {
            Ok(()) => {
                new_root = root.clone();
                started = start_at(&exe, &root, port, &state.api_token);
                "本机服务在新位置起不来，已退回原来的数据目录".into()
            }
            Err(e) => {
                log::error!("没能退回原来的数据目录：{e}");
                format!("本机服务在新位置起不来，也没能退回原来的数据目录：{e}")
            }
        });
    }
    let Some((child, launch)) = started else {
        let reason = outcome.err().map(|e| format!("{e}；")).unwrap_or_default();
        return Err(format!("{reason}本机服务没能重新启动，请关闭 Lectio 后重新打开"));
    };
    if let Ok(mut slot) = state.child.lock() {
        *slot = Some(child);
    }
    if let Ok(mut slot) = state.plan.lock() {
        *slot = Some((launch, port));
    }
    outcome.map(|()| {
        log::info!("数据目录已改为 {}", new_root.display());
        new_root.to_string_lossy().into_owned()
    })
}

/// 在 `root` 上起本机服务、等它就绪；一起来就退出（或者根本起不来）时是 None
fn start_at(exe: &Path, root: &Path, port: u16, token: &str) -> Option<(Child, Launch)> {
    let launch = Launch::Bundled { exe: exe.to_path_buf(), root: root.to_path_buf() };
    match spawn_backend(&launch, port, token) {
        Ok(mut child) => wait_ready(port, &mut child, token).then_some((child, launch)),
        Err(e) => {
            log::error!("本机服务没能启动：{e}");
            None
        }
    }
}

fn crosses_devices(e: &std::io::Error) -> bool {
    // ERROR_NOT_SAME_DEVICE = 17
    e.kind() == ErrorKind::CrossesDevices || e.raw_os_error() == Some(17)
}

/// 搬不动时说人话：最常见的是有文件被别的程序开着（正在播放的视频、Word 里开着的讲义）
fn explain(e: &std::io::Error) -> String {
    match e.raw_os_error() {
        // ERROR_ACCESS_DENIED / ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION
        Some(5 | 32 | 33) => format!("有文件正被别的程序打开（比如正在播放的视频），关掉后再试（{e}）"),
        _ => e.to_string(),
    }
}

/// 把四个顶层目录从 `from` 搬到 `to`（`to` 里没有同名的）。全成功或者全不动
fn move_entries(from: &Path, to: &Path) -> Result<(), String> {
    let present: Vec<&str> = ENTRIES.iter().copied().filter(|name| from.join(name).exists()).collect();

    // 同一块盘：改名
    let mut renamed: Vec<&str> = Vec::new();
    let mut cross = false;
    for name in &present {
        match fs::rename(from.join(name), to.join(name)) {
            Ok(()) => renamed.push(name),
            Err(e) if renamed.is_empty() && crosses_devices(&e) => {
                cross = true;
                break;
            }
            Err(e) => {
                for done in renamed.iter().rev() {
                    let _ = fs::rename(to.join(done), from.join(done));
                }
                return Err(format!("移动 {name} 失败：{}", explain(&e)));
            }
        }
    }
    if !cross {
        return Ok(());
    }

    // 跨盘：先整份复制，全部成功才删老的
    log::info!("跨盘搬数据：先复制 {} → {}", from.display(), to.display());
    for name in &present {
        if let Err(e) = copy_tree(&from.join(name), &to.join(name)) {
            for copied in &present {
                let _ = fs::remove_dir_all(to.join(copied));
            }
            return Err(format!("复制 {name} 失败：{}", explain(&e)));
        }
    }
    for name in &present {
        if let Err(e) = fs::remove_dir_all(from.join(name)) {
            // 新位置已经齐了，老的删不干净只是多占点地方
            log::warn!("新位置已经复制好，旧位置的 {name} 没删干净：{e}");
        }
    }
    Ok(())
}

/// 递归复制，并把每个文件的修改时间设成和原文件一样：两处缓存按「路径 + 大小 + 修改时间」认课件，
/// 修改时间变了就会把渲染图和整章讲义缓存判成失效
fn copy_tree(src: &Path, dst: &Path) -> std::io::Result<()> {
    let meta = fs::symlink_metadata(src)?;
    if meta.is_dir() {
        fs::create_dir_all(dst)?;
        for entry in fs::read_dir(src)? {
            let entry = entry?;
            copy_tree(&entry.path(), &dst.join(entry.file_name()))?;
        }
        return Ok(());
    }
    if meta.file_type().is_symlink() {
        log::warn!("跳过链接：{}", src.display());
        return Ok(());
    }
    fs::copy(src, dst)?;
    if let Ok(modified) = meta.modified() {
        let _ = fs::OpenOptions::new().write(true).open(dst).and_then(|f| f.set_modified(modified));
    }
    Ok(())
}

fn tree_size(path: &Path) -> u64 {
    let Ok(meta) = fs::symlink_metadata(path) else { return 0 };
    if !meta.is_dir() {
        return if meta.file_type().is_symlink() { 0 } else { meta.len() };
    }
    fs::read_dir(path)
        .map(|entries| entries.flatten().map(|e| tree_size(&e.path())).sum())
        .unwrap_or(0)
}

fn human(bytes: u64) -> String {
    let gb = bytes as f64 / 1024.0 / 1024.0 / 1024.0;
    if gb >= 1.0 { format!("{gb:.1} GB") } else { format!("{:.0} MB", bytes as f64 / 1024.0 / 1024.0) }
}

#[cfg(windows)]
fn free_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;

    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(std::iter::once(0)).collect();
    let mut free = 0u64;
    // SAFETY: wide 以 0 结尾；后两个输出参数允许为空
    let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut free, std::ptr::null_mut(), std::ptr::null_mut()) };
    (ok != 0).then_some(free)
}

#[cfg(not(windows))]
fn free_bytes(_path: &Path) -> Option<u64> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Tmp(PathBuf);
    impl Drop for Tmp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    fn tmp(name: &str) -> Tmp {
        let dir = std::env::temp_dir().join(format!("lectio-datadir-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        Tmp(dir)
    }
    fn workspace(root: &Path) {
        fs::create_dir_all(root.join(".state")).unwrap();
        fs::write(root.join(".state").join("agent.db"), b"db").unwrap();
        fs::create_dir_all(root.join("output").join("第1章")).unwrap();
        fs::write(root.join("output").join("第1章").join("notes.md"), "讲义").unwrap();
        fs::create_dir_all(root.join("data").join("imported")).unwrap();
        fs::write(root.join("data").join("imported").join("第1章.ppt"), b"ppt").unwrap();
    }

    #[test]
    fn empty_folder_means_move_and_counts_bytes() {
        let t = tmp("move");
        let (root, target) = (t.0.join("ws"), t.0.join("新位置"));
        workspace(&root);
        fs::create_dir_all(&target).unwrap();
        let plan = inspect(&target, &root).unwrap();
        assert_eq!(plan.mode, Mode::Move);
        assert_eq!(plan.bytes, 2 + "讲义".len() as u64 + 3);
    }

    #[test]
    fn existing_workspace_means_switch() {
        let t = tmp("switch");
        let (root, other) = (t.0.join("ws"), t.0.join("另一份"));
        workspace(&root);
        workspace(&other);
        assert_eq!(inspect(&other, &root).unwrap().mode, Mode::Switch);
    }

    #[test]
    fn refuses_bad_targets() {
        let t = tmp("refuse");
        let root = t.0.join("ws");
        workspace(&root);
        let busy = t.0.join("有东西");
        fs::create_dir_all(&busy).unwrap();
        fs::write(busy.join("别的文件.txt"), "x").unwrap();
        assert!(inspect(&busy, &root).unwrap_err().contains("空文件夹"));
        assert!(inspect(&root, &root).unwrap_err().contains("就是现在"));
        assert!(inspect(&root.join("output"), &root).unwrap_err().contains("里面"));
        assert!(inspect(&t.0, &root).unwrap_err().contains("上级"));
        assert!(inspect(&t.0.join("不存在"), &root).unwrap_err().contains("不存在"));
    }

    #[test]
    fn move_entries_moves_only_workspace_dirs() {
        let t = tmp("entries");
        let (root, target) = (t.0.join("ws"), t.0.join("新位置"));
        workspace(&root);
        fs::write(root.join("别人的文件.txt"), "留下").unwrap();
        fs::create_dir_all(&target).unwrap();
        move_entries(&root, &target).unwrap();
        assert!(target.join("output").join("第1章").join("notes.md").is_file());
        assert!(target.join(".state").join("agent.db").is_file());
        assert!(!root.join("output").exists());
        assert!(root.join("别人的文件.txt").is_file(), "不属于数据目录的东西不能被搬走");
    }

    #[test]
    fn copy_tree_keeps_modified_time() {
        let t = tmp("copy");
        let src = t.0.join("src");
        workspace(&src);
        let file = src.join("data").join("imported").join("第1章.ppt");
        let old = std::time::SystemTime::UNIX_EPOCH + Duration::from_secs(1_700_000_000);
        fs::OpenOptions::new().write(true).open(&file).unwrap().set_modified(old).unwrap();
        copy_tree(&src, &t.0.join("dst")).unwrap();
        let copied = t.0.join("dst").join("data").join("imported").join("第1章.ppt");
        assert_eq!(fs::metadata(copied).unwrap().modified().unwrap(), old);
    }

    #[test]
    #[cfg(windows)]
    fn path_checks_ignore_case() {
        assert!(is_within(Path::new(r"C:\Data\WS\output"), Path::new(r"c:\data\ws")));
        assert!(!is_within(Path::new(r"C:\Data\WS2"), Path::new(r"c:\data\ws")));
        assert_eq!(volume(Path::new(r"D:\a")), volume(Path::new(r"d:\b")));
        assert_ne!(volume(Path::new(r"C:\a")), volume(Path::new(r"D:\a")));
    }

    #[test]
    #[cfg(not(windows))]
    fn path_checks_posix() {
        assert!(is_within(Path::new("/Users/t/WS/output"), Path::new("/Users/t/WS")));
        assert!(!is_within(Path::new("/Users/t/WS2"), Path::new("/Users/t/WS")));
    }
}
