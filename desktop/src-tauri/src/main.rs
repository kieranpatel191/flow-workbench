// Flow 工作台的桌面外壳（macOS / Windows）：
// - 启动时拉起本机后端（studio serve），退出时让它正常关闭（它会顺带关掉 gflow serve）；
// - 窗口直接加载 http://127.0.0.1:8780，界面与浏览器里的完全一样；
// - 通知和角标（macOS Dock 数字 / Windows 任务栏闪烁）由这里订阅后端的实时事件来做，网页拿不到这些原生能力；
// - 后端：本机有开发用的 flow-workbench 仓库（装好了 .venv）就用它；否则用安装包里自带的那份——
//   第一次打开时用自带的 uv 在用户目录里装好 Python 和依赖（约 1–3 分钟，只需一次），之后秒开。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::Duration;

use serde_json::Value;
use tauri::menu::{AboutMetadata, Menu, PredefinedMenuItem, Submenu};
use tauri::{AppHandle, Manager, RunEvent, Runtime, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_notification::NotificationExt;

const PORT: u16 = 8780;
const ORIGIN: &str = "http://127.0.0.1:8780";

static BADGE: AtomicI64 = AtomicI64::new(0);
static ALLOW_EXIT: AtomicBool = AtomicBool::new(false);
static BOOTING: AtomicBool = AtomicBool::new(false);

struct Backend(Mutex<Option<Child>>);

/// 正在准备运行环境的 uv（退出应用时要一起停掉，否则它会在后台继续跑）
static SETUP: Mutex<Option<Child>> = Mutex::new(None);
const SETUP_TIMEOUT: Duration = Duration::from_secs(20 * 60);

fn home() -> PathBuf {
    let v = if cfg!(windows) { std::env::var("USERPROFILE") } else { std::env::var("HOME") };
    PathBuf::from(v.unwrap_or_else(|_| ".".into()))
}

// ---------------------------------------------------------------- 找后端
/// 仓库目录里的后端程序（uv 环境里的 studio）
fn studio_in(repo: &Path) -> PathBuf {
    if cfg!(windows) {
        repo.join("backend").join(".venv").join("Scripts").join("studio.exe")
    } else {
        repo.join("backend").join(".venv").join("bin").join("studio")
    }
}

fn saved_repo_file(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_config_dir().ok().map(|d| d.join("backend-repo.txt"))
}

/// 开发用的后端：环境变量 → 你选过的文件夹 → 构建时的仓库 → 几个常见位置（都要求 .venv 已装好）
fn find_dev_backend(app: &AppHandle) -> Option<PathBuf> {
    if let Ok(p) = std::env::var("FLOW_STUDIO_BACKEND") {
        let p = PathBuf::from(p);
        if p.is_file() {
            return Some(p);
        }
    }
    let mut repos: Vec<PathBuf> = Vec::new();
    if let Some(f) = saved_repo_file(app) {
        if let Ok(s) = fs::read_to_string(f) {
            repos.push(PathBuf::from(s.trim()));
        }
    }
    repos.push(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join(".."));
    let h = home();
    for rel in ["development/flow-workbench", "flow-workbench", "Documents/flow-workbench", "Desktop/flow-workbench", "code/flow-workbench", "Projects/flow-workbench"] {
        repos.push(h.join(rel));
    }
    repos.into_iter().map(|r| studio_in(&r)).find(|p| p.is_file())
}

fn log_path() -> PathBuf {
    if cfg!(windows) {
        data_root().join("Logs").join("backend.log")
    } else {
        home().join("Library/Logs/FlowStudio/backend.log")
    }
}

// ---------------------------------------------------------------- 安装包自带的后端
/// 本机可写的数据目录：Windows 在 %LOCALAPPDATA%\FlowStudio（路径短，避开 260 字符限制），macOS 在「应用程序支持」
fn data_root() -> PathBuf {
    if cfg!(windows) {
        let base = std::env::var("LOCALAPPDATA").map(PathBuf::from).unwrap_or_else(|_| home().join("AppData").join("Local"));
        base.join("FlowStudio")
    } else {
        home().join("Library/Application Support/FlowStudio")
    }
}

/// 安装包里的 runtime/：backend 源码与 uv.lock、界面 app/、bin/uv
fn bundled_runtime(app: &AppHandle) -> Option<PathBuf> {
    let r = app.path().resource_dir().ok()?.join("runtime");
    let uv = r.join("bin").join(if cfg!(windows) { "uv.exe" } else { "uv" });
    (uv.is_file() && r.join("backend").join("uv.lock").is_file()).then_some(r)
}

fn venv_studio(venv: &Path) -> PathBuf {
    if cfg!(windows) { venv.join("Scripts").join("studio.exe") } else { venv.join("bin").join("studio") }
}

/// 版本 + 依赖锁 + 后端源码的指纹：变了（升级应用）就重新同步一次环境
fn runtime_stamp(rt: &Path) -> String {
    fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
        let Ok(rd) = fs::read_dir(dir) else { return };
        for e in rd.flatten() {
            let p = e.path();
            if p.is_dir() { walk(&p, out) } else { out.push(p) }
        }
    }
    let backend = rt.join("backend");
    let mut files = vec![backend.join("uv.lock"), backend.join("pyproject.toml")];
    let mut src = Vec::new();
    walk(&backend.join("src"), &mut src);
    src.sort();
    files.extend(src);
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    let mut feed = |b: &[u8]| for x in b { h ^= *x as u64; h = h.wrapping_mul(0x0100_0000_01b3); };
    feed(env!("CARGO_PKG_VERSION").as_bytes());
    for f in files {
        feed(f.strip_prefix(&backend).unwrap_or(&f).to_string_lossy().replace('\\', "/").as_bytes());
        feed(&fs::read(&f).unwrap_or_default());
    }
    format!("{}-{h:016x}", env!("CARGO_PKG_VERSION"))
}

fn uv_command(uv: &Path) -> Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let mut c = Command::new(uv);
        c.creation_flags(0x0800_0000);
        c
    }
    #[cfg(not(windows))]
    {
        // 同 backend_command：经交互式 zsh 拿到 ~/.zshrc 里的代理，下载 Python 和依赖才连得上
        let mut c = Command::new("/bin/zsh");
        c.arg("-ilc").arg("exec \"$0\" \"$@\"").arg(uv);
        c
    }
}

/// 把 uv 的输出翻成一句给人看的进度
fn progress_line(line: &str) -> Option<String> {
    let l = line.trim();
    let lower = l.to_ascii_lowercase();
    if lower.contains("cpython") && (lower.contains("download") || lower.contains("install")) {
        return Some("正在下载 Python…".into());
    }
    if lower.starts_with("resolved") || lower.starts_with("using cpython") || lower.starts_with("creating virtual") {
        return Some("正在准备依赖清单…".into());
    }
    if lower.starts_with("downloading") || lower.starts_with("downloaded") || lower.starts_with("prepared") {
        let what = l.split_whitespace().nth(1).unwrap_or("");
        return Some(if what.is_empty() { "正在下载依赖…".into() } else { format!("正在下载依赖：{what}") });
    }
    if lower.starts_with("installed") || lower.starts_with("built") || lower.starts_with("building") {
        return Some("正在安装依赖…".into());
    }
    None
}

/// 确保自带后端的环境已装好；返回 studio 程序路径。第一次会下载 Python 和依赖。
fn prepare_runtime(rt: &Path, window: &WebviewWindow) -> Result<PathBuf, String> {
    let data = data_root().join("runtime");
    let venv = data.join("venv");
    let studio = venv_studio(&venv);
    let stamp = runtime_stamp(rt);
    let stamp_file = data.join("ready.txt");
    if studio.is_file() && fs::read_to_string(&stamp_file).map(|s| s.trim() == stamp).unwrap_or(false) {
        return Ok(studio);
    }
    let first = !studio.is_file();
    show_progress(window, if first { "第一次打开，正在准备运行环境" } else { "应用已更新，正在同步运行环境" },
        if first { "下载 Python 和依赖，约 1–3 分钟，只需要这一次" } else { "通常十几秒" });
    fs::create_dir_all(&data).map_err(|e| format!("建不了数据目录 {}：{e}", data.display()))?;
    let log = data.join("setup.log");
    let uv = rt.join("bin").join(if cfg!(windows) { "uv.exe" } else { "uv" });
    let mut cmd = uv_command(&uv);
    // --no-editable：把后端装进环境本身，不留指向安装目录的 .pth（目录名「Flow 工作台」含中文，Python 3.12 按系统代码页读 .pth 会乱码）
    cmd.args(["sync", "--frozen", "--no-dev", "--no-editable", "--reinstall-package", "flow-studio", "--python", "3.12", "--project"]).arg(rt.join("backend"))
        .env("UV_PROJECT_ENVIRONMENT", &venv)
        .env("UV_PYTHON_INSTALL_DIR", data.join("python"))
        .env("UV_CACHE_DIR", data.join("cache"))
        .env("UV_PYTHON_PREFERENCE", "only-managed")
        .env("UV_NO_CONFIG", "1")
        .env("NO_COLOR", "1")
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("自带的 uv 没能运行：{e}"))?;
    let out = child.stdout.take();
    let err = child.stderr.take();
    *SETUP.lock().unwrap() = Some(child);
    let tail: std::sync::Arc<Mutex<Vec<String>>> = Default::default();
    let mut readers = Vec::new();
    for pipe in [out.map(|p| Box::new(p) as Box<dyn std::io::Read + Send>), err.map(|p| Box::new(p) as Box<dyn std::io::Read + Send>)].into_iter().flatten() {
        let (w, tail, log) = (window.clone(), tail.clone(), log.clone());
        readers.push(thread::spawn(move || {
            let mut f = OpenOptions::new().create(true).append(true).open(&log).ok();
            for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                if let Some(f) = f.as_mut() {
                    use std::io::Write;
                    let _ = writeln!(f, "{line}");
                }
                if let Some(p) = progress_line(&line) {
                    show_step(&w, &p);
                }
                let mut t = tail.lock().unwrap();
                t.push(line);
                if t.len() > 8 {
                    t.remove(0);
                }
            }
        }));
    }
    // 等 uv 结束：超过 20 分钟就停掉；退出应用时 SETUP 会被清空（uv 已被停掉）
    let started = std::time::Instant::now();
    let status = loop {
        let mut guard = SETUP.lock().unwrap();
        let Some(c) = guard.as_mut() else { return Err("准备运行环境被中断了".into()) };
        match c.try_wait() {
            Ok(Some(st)) => {
                guard.take();
                break st;
            }
            Ok(None) if started.elapsed() > SETUP_TIMEOUT => {
                let mut c = guard.take().unwrap();
                drop(guard);
                stop_backend(&mut c);
                return Err(format!("准备运行环境超过 20 分钟还没完成，已经停下。多半是网络太慢或连不上下载地址。\n完整日志：\n{}", log.display()));
            }
            Ok(None) => {}
            Err(e) => return Err(e.to_string()),
        }
        drop(guard);
        thread::sleep(Duration::from_millis(300));
    };
    for r in readers {
        let _ = r.join();
    }
    if !status.success() || !studio.is_file() {
        let t = tail.lock().unwrap().join("\n");
        return Err(format!("准备运行环境失败（多半是网络连不上 Python 或 PyPI 的下载地址）。\n{t}\n完整日志：\n{}", log.display()));
    }
    let _ = fs::write(&stamp_file, &stamp);
    // 下载缓存装完就用不到了（约 270 MB）。环境里的文件是复制或硬链接过去的，删缓存不影响已装好的环境
    let _ = fs::remove_dir_all(data.join("cache"));
    Ok(studio)
}

/// 启动用的后端：(studio 程序, 界面目录)。界面目录只有自带后端才需要指定。
fn resolve_backend(app: &AppHandle, window: &WebviewWindow) -> Result<(PathBuf, Option<PathBuf>), String> {
    if let Some(bin) = find_dev_backend(app) {
        return Ok((bin, None));
    }
    let Some(rt) = bundled_runtime(app) else {
        return Err("安装包里没有自带后端（开发版需要先运行 desktop/scripts/stage-runtime.sh）".into());
    };
    let bin = prepare_runtime(&rt, window)?;
    Ok((bin, Some(rt.join("app"))))
}

fn port_open() -> bool {
    TcpStream::connect_timeout(&([127, 0, 0, 1], PORT).into(), Duration::from_millis(300)).is_ok()
}

/// 已经有后端在跑（比如开发时手动起的）就直接用；否则拉起一个。
fn start_backend(bin: &Path, app_dir: Option<&Path>) -> Result<Option<Child>, String> {
    if port_open() {
        return Ok(None);
    }
    let log = log_path();
    let _ = fs::create_dir_all(log.parent().unwrap());
    let out = OpenOptions::new().create(true).append(true).open(&log).map_err(|e| e.to_string())?;
    let err = out.try_clone().map_err(|e| e.to_string())?;
    let mut cmd = backend_command(bin);
    if let Some(d) = app_dir {
        cmd.env("FLOW_STUDIO_APP_DIR", d);
    }
    cmd.env("PYTHONUTF8", "1").env("PYTHONIOENCODING", "utf-8").env("GFLOW_CLI_UPDATE_CHECK", "0");
    cmd.stdin(Stdio::null()).stdout(out).stderr(err);
    cmd.spawn().map(Some).map_err(|e| format!("后端没能启动：{e}"))
}

#[cfg(not(windows))]
fn backend_command(bin: &Path) -> Command {
    // 用交互式 zsh 启动：从访达打开的应用拿不到 ~/.zshrc 里的代理等环境变量，gflow 会连不上 Google。
    let mut c = Command::new("/bin/zsh");
    c.arg("-ilc").arg(format!("exec \"$0\" serve --port {PORT}")).arg(bin);
    c
}

#[cfg(windows)]
fn backend_command(bin: &Path) -> Command {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000; // 不弹黑色命令行窗口
    let mut c = Command::new(bin);
    c.args(["serve", "--port", &PORT.to_string()]).creation_flags(CREATE_NO_WINDOW);
    c
}

/// 让后端正常退出（会关掉 gflow serve）；Windows 没有 SIGTERM，就连同子进程一起结束。
fn stop_backend(child: &mut Child) {
    #[cfg(not(windows))]
    {
        let _ = Command::new("/bin/kill").args(["-TERM", &child.id().to_string()]).status();
        for _ in 0..50 {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = Command::new("taskkill").args(["/PID", &child.id().to_string(), "/T", "/F"]).creation_flags(0x0800_0000).status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn js_str(s: &str) -> String {
    serde_json::to_string(s).unwrap()
}

fn show_error(window: &WebviewWindow, title: &str, detail: &str, can_pick: bool) {
    let _ = window.eval(format!("window.showError && showError({}, {}, {})", js_str(title), js_str(detail), can_pick));
}

fn show_progress(window: &WebviewWindow, title: &str, detail: &str) {
    let _ = window.eval(format!("window.showProgress && showProgress({}, {})", js_str(title), js_str(detail)));
}

fn show_step(window: &WebviewWindow, step: &str) {
    let _ = window.eval(format!("window.showStep && showStep({})", js_str(step)));
}

/// 找后端 → 拉起 → 等就绪 → 窗口切到工作台 → 开始收事件
fn boot(app: AppHandle, window: WebviewWindow) {
    if BOOTING.swap(true, Ordering::SeqCst) {
        return;
    }
    thread::spawn(move || {
        let done = |w: &WebviewWindow, t: &str, d: &str, pick: bool| {
            show_error(w, t, d, pick);
            BOOTING.store(false, Ordering::SeqCst);
        };
        show_progress(&window, "正在启动工作台…", "启动 gflow 引擎，通常几秒钟");
        let child = if port_open() {
            None
        } else {
            let (bin, app_dir) = match resolve_backend(&app, &window) {
                Ok(v) => v,
                Err(e) => return done(&window, "运行环境没准备好", &e, false),
            };
            show_progress(&window, "正在启动工作台…", "启动 gflow 引擎，通常几秒钟");
            match start_backend(&bin, app_dir.as_deref()) {
                Ok(c) => c,
                Err(e) => return done(&window, "工作台后端没起来", &e, false),
            }
        };
        *app.state::<Backend>().0.lock().unwrap() = child;
        for _ in 0..240 {
            if port_open() {
                let _ = window.navigate(url::Url::parse(&format!("{ORIGIN}/")).unwrap());
                let h = app.clone();
                thread::spawn(move || watch_events(h));
                BOOTING.store(false, Ordering::SeqCst);
                return;
            }
            thread::sleep(Duration::from_millis(250));
        }
        let detail = format!("等了 60 秒还没响应。日志在\n{}", log_path().display());
        done(&window, "工作台后端没响应", &detail, false);
    });
}

/// 启动页上的「重试」
#[tauri::command]
fn retry_boot(app: AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        boot(app.clone(), w);
    }
}

/// 启动页上的「改用本机的 flow-workbench 仓库」（开发者用）
#[tauri::command]
async fn choose_backend(app: AppHandle) -> Result<String, String> {
    let picked = app.dialog().file().set_title("选择 flow-workbench 仓库文件夹").blocking_pick_folder();
    let Some(dir) = picked.and_then(|p| p.into_path().ok()) else {
        return Err("没有选择".into());
    };
    let bin = studio_in(&dir);
    if !bin.is_file() {
        return Err(format!("这个文件夹里还没装好后端：{}\n在它的 backend 目录运行 uv sync 再试", bin.display()));
    }
    if let Some(f) = saved_repo_file(&app) {
        let _ = fs::create_dir_all(f.parent().unwrap());
        let _ = fs::write(f, dir.display().to_string());
    }
    if let Some(w) = app.get_webview_window("main") {
        boot(app.clone(), w);
    }
    Ok(dir.display().to_string())
}

// ---------------------------------------------------------------- 通知与角标
fn http() -> reqwest::blocking::Client {
    reqwest::blocking::Client::builder().no_proxy().timeout(None::<Duration>).build().expect("http client")
}

/// 还在 Flow 上跑的任务数（退出前提醒用）
fn active_tasks() -> usize {
    let Ok(client) = reqwest::blocking::Client::builder().no_proxy().timeout(Duration::from_millis(1200)).build() else { return 0 };
    let Ok(resp) = client.get(format!("{ORIGIN}/api/state")).send() else { return 0 };
    let Ok(v) = resp.text().map(|t| serde_json::from_str::<Value>(&t).unwrap_or(Value::Null)) else { return 0 };
    v["tasks"].as_array().map_or(0, |ts| ts.iter().filter(|t| matches!(t["stage"].as_str(), Some("submitted" | "generating"))).count())
}

fn set_badge(app: &AppHandle, n: i64) {
    BADGE.store(n, Ordering::SeqCst);
    if let Some(w) = app.get_webview_window("main") {
        #[cfg(target_os = "macos")]
        {
            let _ = w.set_badge_count(if n > 0 { Some(n) } else { None });
        }
        #[cfg(not(target_os = "macos"))]
        {
            // Windows：任务栏图标闪一下，直到你切回窗口
            let _ = w.request_user_attention(if n > 0 { Some(tauri::UserAttentionType::Informational) } else { None });
        }
    }
}

fn window_focused(app: &AppHandle) -> bool {
    app.get_webview_window("main").map(|w| w.is_focused().unwrap_or(false) && w.is_visible().unwrap_or(false)).unwrap_or(false)
}

fn short(s: &str, n: usize) -> String {
    let t: String = s.chars().take(n).collect();
    if s.chars().count() > n { format!("{t}…") } else { t }
}

/// 把一条后端事件变成系统通知（只在窗口不在前台时打扰你）
fn on_event(app: &AppHandle, kind: &str, raw: &str) {
    let Ok(v) = serde_json::from_str::<Value>(raw) else { return };
    let d = &v["data"];
    let reasons = || d["reasons"].as_array().map(|a| a.iter().filter_map(|x| x.as_str()).collect::<Vec<_>>().join("；")).unwrap_or_default();
    let what = |task: &Value| {
        let p = task["prompt_preview"].as_str().unwrap_or("").trim();
        if p.is_empty() { "一个任务".to_string() } else { format!("「{}」", short(p, 28)) }
    };
    let msg: Option<(String, String)> = match kind {
        "task.stage" => match d["to"].as_str() {
            Some("done") => Some(("生成完成".into(), format!("{} 已经出片，回到工作台查看", what(&d["task"])))),
            Some("failed") => Some(("没有生成出来".into(), format!("{} 失败了，工作台里有原因和对策", what(&d["task"])))),
            Some("unknown") => Some(("结果不明".into(), format!("{} 没拿到确认，可能已经在生成", what(&d["task"])))),
            _ => None,
        },
        "spend.approval" => Some(("需要你批准".into(), format!("这次约 {} 点：{}", d["credits"].as_i64().map_or("—".into(), |c| c.to_string()), reasons()))),
        "job.rejected" => {
            let r = reasons();
            if r.contains("你拒绝了") { None } else { Some(("没有提交，没扣点".into(), r)) }
        }
        "pace.cooldown" if d["active"].as_bool() == Some(true) => Some(("Flow 暂时拒绝了提交".into(), "工作台已自动冷却，冷却结束后再继续".into())),
        _ => None,
    };
    let Some((title, body)) = msg else { return };
    if window_focused(app) {
        return;
    }
    set_badge(app, BADGE.load(Ordering::SeqCst) + 1);
    let _ = app.notification().builder().title(title).body(body).show();
}

/// 订阅后端的实时事件（SSE），断了就重连
fn watch_events(app: AppHandle) {
    let client = http();
    loop {
        if let Ok(resp) = client.get(format!("{ORIGIN}/api/events")).send() {
            let mut kind = String::new();
            for line in BufReader::new(resp).lines() {
                let Ok(line) = line else { break };
                if let Some(k) = line.strip_prefix("event:") {
                    kind = k.trim().to_string();
                } else if let Some(d) = line.strip_prefix("data:") {
                    on_event(&app, &kind, d.trim());
                } else if line.is_empty() {
                    kind.clear();
                }
            }
        }
        thread::sleep(Duration::from_secs(3));
    }
}

// ---------------------------------------------------------------- 打开链接 / 在访达或资源管理器里显示
/// 只在「在访达中显示」时用：路径必须在你的用户目录里、且确实存在
fn reveal(url: &url::Url) {
    let Some((_, p)) = url.query_pairs().find(|(k, _)| k == "path") else { return };
    let Ok(path) = fs::canonicalize(p.as_ref()) else { return };
    let Ok(h) = fs::canonicalize(home()) else { return };
    if !path.starts_with(&h) {
        return;
    }
    #[cfg(windows)]
    {
        let s = path.display().to_string();
        let s = s.strip_prefix(r"\\?\").unwrap_or(&s).to_string();
        let _ = Command::new("explorer").arg(format!("/select,{s}")).status();
    }
    #[cfg(not(windows))]
    {
        let _ = Command::new("/usr/bin/open").arg("-R").arg(path).status();
    }
}

fn open_external(url: &url::Url) {
    if !matches!(url.scheme(), "http" | "https") {
        return;
    }
    #[cfg(windows)]
    {
        let _ = Command::new("explorer").arg(url.as_str()).status();
    }
    #[cfg(not(windows))]
    {
        let _ = Command::new("/usr/bin/open").arg(url.as_str()).status();
    }
}

fn is_local_page(url: &url::Url) -> bool {
    // macOS 上本地页面是 tauri://localhost，Windows 上是 http://tauri.localhost
    url.scheme() == "tauri" || url.host_str() == Some("tauri.localhost") || url.as_str().starts_with(ORIGIN) || url.scheme() == "about"
}

// 每个页面加载前注入：标记「在桌面应用里」与平台；macOS 用系统红绿灯替换设计稿画的，并让工具栏空白处可以拖动窗口
const INIT_JS: &str = r#"
(function () {
  var win = /Windows/.test(navigator.userAgent);
  // Windows（WebView2）执行这段时 <html> 还没建出来，要等它出现再加标记（macOS 上一开始就有）
  function mark() { var d = document.documentElement; if (!d) return false; d.classList.add("in-app", win ? "os-win" : "os-mac"); return true; }
  if (!mark()) new MutationObserver(function (_, o) { if (mark()) o.disconnect(); }).observe(document, { childList: true });
  if (location.origin !== "http://127.0.0.1:8780") return;
  var css = ".in-app .lights{visibility:hidden}.os-win .lights{display:none}.in-app .tb{-webkit-user-select:none;user-select:none;cursor:default}";
  document.addEventListener("DOMContentLoaded", function () { var s = document.createElement("style"); s.textContent = css; document.head.append(s); });
  if (win) return;   // Windows 用系统标题栏，不需要自己处理拖动
  var skip = "button,input,textarea,select,a,label,[role=button],[contenteditable],.search,.conn,.seg,.chip,kbd";
  document.addEventListener("mousedown", function (e) {
    if (e.button !== 0 || !e.target.closest) return;
    var tb = e.target.closest(".tb"); if (!tb || e.target.closest(skip)) return;
    var t = window.__TAURI_INTERNALS__; if (!t || !t.invoke) return;
    e.preventDefault();
    t.invoke(e.detail === 2 ? "plugin:window|internal_toggle_maximize" : "plugin:window|start_dragging");
  });
})();
"#;

/// 中文菜单栏（Tauri 默认菜单是英文的）
fn zh_menu<R: Runtime>(h: &AppHandle<R>) -> tauri::Result<Menu<R>> {
    let name = "Flow 工作台";
    let about = AboutMetadata { name: Some(name.into()), version: Some(env!("CARGO_PKG_VERSION").into()), ..Default::default() };
    Menu::with_items(h, &[
        &Submenu::with_items(h, name, true, &[
            &PredefinedMenuItem::about(h, Some("关于 Flow 工作台"), Some(about))?,
            &PredefinedMenuItem::separator(h)?,
            &PredefinedMenuItem::services(h, Some("服务"))?,
            &PredefinedMenuItem::separator(h)?,
            &PredefinedMenuItem::hide(h, Some("隐藏 Flow 工作台"))?,
            &PredefinedMenuItem::hide_others(h, Some("隐藏其他"))?,
            &PredefinedMenuItem::show_all(h, Some("全部显示"))?,
            &PredefinedMenuItem::separator(h)?,
            &PredefinedMenuItem::quit(h, Some("退出 Flow 工作台"))?,
        ])?,
        &Submenu::with_items(h, "编辑", true, &[
            &PredefinedMenuItem::undo(h, Some("撤销"))?,
            &PredefinedMenuItem::redo(h, Some("重做"))?,
            &PredefinedMenuItem::separator(h)?,
            &PredefinedMenuItem::cut(h, Some("剪切"))?,
            &PredefinedMenuItem::copy(h, Some("拷贝"))?,
            &PredefinedMenuItem::paste(h, Some("粘贴"))?,
            &PredefinedMenuItem::select_all(h, Some("全选"))?,
        ])?,
        &Submenu::with_items(h, "窗口", true, &[
            &PredefinedMenuItem::minimize(h, Some("最小化"))?,
            &PredefinedMenuItem::maximize(h, Some("缩放"))?,
            &PredefinedMenuItem::fullscreen(h, Some("进入全屏幕"))?,
            &PredefinedMenuItem::separator(h)?,
            &PredefinedMenuItem::close_window(h, Some("关闭窗口"))?,
        ])?,
    ])
}

fn main() {
    let mut builder = tauri::Builder::default();
    if cfg!(target_os = "macos") {
        builder = builder.menu(zh_menu);   // Windows 上不显示菜单栏，快捷键照常可用
    }
    let app = builder
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.show();
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![choose_backend, retry_boot])
        .setup(|app| {
            #[allow(unused_mut)]
            let mut wb = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Flow 工作台")
                .inner_size(1440.0, 900.0)
                .min_inner_size(980.0, 640.0)
                .disable_drag_drop_handler() // 交给网页处理：从访达 / 资源管理器拖文件进来
                .initialization_script(INIT_JS)
                .on_navigation(|url| {
                    if url.scheme() == "flowstudio" {
                        if url.host_str() == Some("reveal") {
                            reveal(url);
                        }
                        return false;
                    }
                    let ok = is_local_page(url);
                    if !ok {
                        open_external(url);
                    }
                    ok
                });
            #[cfg(target_os = "macos")]
            {
                wb = wb
                    .title_bar_style(tauri::TitleBarStyle::Overlay)
                    .hidden_title(true)
                    .traffic_light_position(tauri::LogicalPosition::new(18.0, 25.0));
            }
            let window = wb.build()?;
            app.manage(Backend(Mutex::new(None)));
            boot(app.handle().clone(), window);
            Ok(())
        })
        .on_window_event(|window, event| match event {
            // macOS：关窗口只是藏起来（像「邮件」那样），后台任务继续跑；⌘Q 才真正退出。Windows 关窗口就是退出。
            WindowEvent::CloseRequested { api, .. } if cfg!(target_os = "macos") => {
                api.prevent_close();
                let _ = window.hide();
            }
            WindowEvent::Focused(true) => set_badge(window.app_handle(), 0),
            _ => {}
        })
        .build(tauri::generate_context!())
        .expect("启动失败");

    app.run(|app, event| match event {
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.show();
                let _ = w.set_focus();
            }
        }
        RunEvent::ExitRequested { api, .. } => {
            if ALLOW_EXIT.load(Ordering::SeqCst) {
                return;
            }
            let n = active_tasks();
            if n == 0 {
                ALLOW_EXIT.store(true, Ordering::SeqCst);
                return;
            }
            api.prevent_exit();
            let h = app.clone();
            app.dialog()
                .message(format!("还有 {n} 个任务正在 Flow 上生成。退出会停掉 gflow，这些任务的结果要下次打开时才能对上，可能显示为「结果不明」。"))
                .title("要现在退出吗？")
                .kind(MessageDialogKind::Warning)
                .buttons(MessageDialogButtons::OkCancelCustom("退出".into(), "先不退出".into()))
                .show(move |ok| {
                    if ok {
                        ALLOW_EXIT.store(true, Ordering::SeqCst);
                        h.exit(0);
                    }
                });
        }
        RunEvent::Exit => {
            if let Some(mut c) = SETUP.lock().unwrap().take() {
                stop_backend(&mut c);
            }
            if let Some(b) = app.try_state::<Backend>() {
                if let Some(mut child) = b.0.lock().unwrap().take() {
                    stop_backend(&mut child);
                }
            }
        }
        _ => {}
    });
}
