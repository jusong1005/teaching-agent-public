//! 本机服务的「同生共死」。
//!
//! 以前只在壳**正常退出**时（`RunEvent::Exit`）用 `taskkill /T` 结束自己起的后端。
//! 壳崩溃、被任务管理器结束、开发时被 `tauri dev` 重启，都收不到这个事件，后端就成了孤儿：
//! 继续占着 8765，下次启动壳还把它当成「已在运行的本机服务」直接复用——跑的是旧代码。
//!
//! 两层防护：
//! 1. **Job Object**（Windows）：后端一起来就挂进一个设了 `KILL_ON_JOB_CLOSE` 的作业对象。
//!    作业句柄只有壳持有，壳进程一没（不管怎么没的），系统关句柄、连带结束作业里的所有进程；
//!    后端起的生成任务（子进程）自动继承同一个作业，一起结束。
//! 2. **认出孤儿**：后端启动时带上 `LECTIO_SHELL_PID`，`/api/health` 原样报回来。
//!    壳启动时发现 8765 上的后端是一个**已经不在的壳**起的，就先结束它再起新的。
//!    老师（或开发者）自己在命令行起的后端没有这个标记，照旧复用。

/// 后端从这个环境变量知道是哪个壳起的它（`/api/health` 的 `shellPid`）
pub const SHELL_PID_ENV: &str = "LECTIO_SHELL_PID";

#[cfg(windows)]
mod imp {
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use std::sync::OnceLock;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, STILL_ACTIVE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation, SetInformationJobObject,
    };
    use windows_sys::Win32::System::Threading::{GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};

    /// 作业句柄。**故意从不关闭**：它要活到壳进程结束，由系统替我们关（关的那一刻连带结束后端）。
    struct Job(HANDLE);
    // 句柄只是一个内核对象的编号，跨线程用没有问题
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    static JOB: OnceLock<Option<Job>> = OnceLock::new();

    fn job() -> Option<HANDLE> {
        JOB.get_or_init(|| unsafe {
            let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if handle.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const core::ffi::c_void,
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                CloseHandle(handle);
                return None;
            }
            Some(Job(handle))
        })
        .as_ref()
        .map(|job| job.0)
    }

    /// 把刚起的后端挂进作业。失败（极少见）只记日志：正常退出时还有 `taskkill` 兜底
    pub fn adopt(child: &Child) -> bool {
        let Some(job) = job() else { return false };
        unsafe { AssignProcessToJobObject(job, child.as_raw_handle() as HANDLE) != 0 }
    }

    /// 这个进程还在不在
    pub fn alive(pid: u32) -> bool {
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle.is_null() {
                return false;
            }
            let mut code = 0u32;
            let ok = GetExitCodeProcess(handle, &mut code);
            CloseHandle(handle);
            ok != 0 && code == STILL_ACTIVE as u32
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use std::process::{Command, Stdio};

    pub fn adopt(_child: &std::process::Child) -> bool {
        false
    }
    pub fn alive(pid: u32) -> bool {
        Command::new("kill")
            .args(["-0", &pid.to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false)
    }
}

pub use imp::{adopt, alive};
