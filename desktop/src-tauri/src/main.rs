// Flow 工作台的 Mac 外壳：
// - 启动时拉起本机后端（studio serve），退出时让它正常关闭（它会顺带关掉 gflow serve）；
// - 窗口直接加载 http://127.0.0.1:8780，界面与浏览器里的完全一样；
// - 通知和 Dock 角标由这里订阅后端的实时事件来做，网页本身拿不到这些原生能力。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader};
use std::net::TcpStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::Duration;

use serde_json::Value;
use tauri::menu::{AboutMetadata, Menu, PredefinedMenuItem, Submenu};
use tauri::{AppHandle, Manager, RunEvent, Runtime, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_notification::NotificationExt;

const PORT: u16 = 8780;
const ORIGIN: &str = "http://127.0.0.1:8780";

static BADGE: AtomicI64 = AtomicI64::new(0);
static ALLOW_EXIT: AtomicBool = AtomicBool::new(false);

struct Backend(Mutex<Option<Child>>);

fn home() -> PathBuf {
    PathBuf::from(std::env::var("HOME").unwrap_or_else(|_| "/tmp".into()))
}

/// 后端可执行文件：默认用仓库里 uv 环境的 studio。
/// 这样上游 gflow-cli 升级（在 backend 目录 uv sync）不需要重新打包应用。
fn backend_bin() -> PathBuf {
    if let Ok(p) = std::env::var("FLOW_STUDIO_BACKEND") {
        return PathBuf::from(p);
    }
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../backend/.venv/bin/studio")
}

fn log_path() -> PathBuf {
    home().join("Library/Logs/FlowStudio/backend.log")
}

fn port_open() -> bool {
    TcpStream::connect_timeout(&([127, 0, 0, 1], PORT).into(), Duration::from_millis(300)).is_ok()
}

/// 已经有后端在跑（比如开发时手动起的）就直接用；否则拉起一个。
/// 用交互式 zsh 启动：从访达打开的应用拿不到 ~/.zshrc 里的代理等环境变量，gflow 会连不上 Google。
fn start_backend() -> Result<Option<Child>, String> {
    if port_open() {
        return Ok(None);
    }
    let bin = backend_bin();
    if !bin.exists() {
        return Err(format!("找不到后端程序：\n{}\n在仓库的 backend 目录运行 uv sync 后再打开", bin.display()));
    }
    let log = log_path();
    let _ = fs::create_dir_all(log.parent().unwrap());
    let out = OpenOptions::new().create(true).append(true).open(&log).map_err(|e| e.to_string())?;
    let err = out.try_clone().map_err(|e| e.to_string())?;
    Command::new("/bin/zsh")
        .arg("-ilc")
        .arg(format!("exec \"$0\" serve --port {PORT}"))
        .arg(&bin)
        .stdin(Stdio::null())
        .stdout(out)
        .stderr(err)
        .spawn()
        .map(Some)
        .map_err(|e| format!("后端没能启动：{e}"))
}

/// 先请它正常退出（uvicorn 会关掉 gflow serve），5 秒还没退再强制结束。
fn stop_backend(child: &mut Child) {
    let _ = Command::new("/bin/kill").args(["-TERM", &child.id().to_string()]).status();
    for _ in 0..50 {
        if let Ok(Some(_)) = child.try_wait() {
            return;
        }
        thread::sleep(Duration::from_millis(100));
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn http() -> reqwest::blocking::Client {
    reqwest::blocking::Client::builder()
        .no_proxy()
        .timeout(None::<Duration>)
        .build()
        .expect("http client")
}

/// 还在 Flow 上跑的任务数（退出前提醒用）
fn active_tasks() -> usize {
    let Ok(client) = reqwest::blocking::Client::builder().no_proxy().timeout(Duration::from_millis(1200)).build() else { return 0 };
    let Ok(resp) = client.get(format!("{ORIGIN}/api/state")).send() else { return 0 };
    let Ok(v) = resp.text().map(|t| serde_json::from_str::<Value>(&t).unwrap_or(Value::Null)) else { return 0 };
    v["tasks"].as_array().map_or(0, |ts| {
        ts.iter()
            .filter(|t| matches!(t["stage"].as_str(), Some("submitted" | "generating")))
            .count()
    })
}

fn set_badge(app: &AppHandle, n: i64) {
    BADGE.store(n, Ordering::SeqCst);
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.set_badge_count(if n > 0 { Some(n) } else { None });
    }
}

fn window_focused(app: &AppHandle) -> bool {
    app.get_webview_window("main")
        .map(|w| w.is_focused().unwrap_or(false) && w.is_visible().unwrap_or(false))
        .unwrap_or(false)
}

fn short(s: &str, n: usize) -> String {
    let t: String = s.chars().take(n).collect();
    if s.chars().count() > n { format!("{t}…") } else { t }
}

/// 把一条后端事件变成系统通知（只在窗口不在前台时打扰你）
fn on_event(app: &AppHandle, kind: &str, raw: &str) {
    let Ok(v) = serde_json::from_str::<Value>(raw) else { return };
    let d = &v["data"];
    let reasons = || {
        d["reasons"].as_array().map(|a| a.iter().filter_map(|x| x.as_str()).collect::<Vec<_>>().join("；")).unwrap_or_default()
    };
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
        "spend.approval" => Some((
            "需要你批准".into(),
            format!("这次约 {} 点：{}", d["credits"].as_i64().map_or("—".into(), |c| c.to_string()), reasons()),
        )),
        "job.rejected" => {
            let r = reasons();
            if r.contains("你拒绝了") { None } else { Some(("没有提交，没扣点".into(), r)) }
        }
        "pace.cooldown" if d["active"].as_bool() == Some(true) => {
            Some(("Flow 暂时拒绝了提交".into(), "工作台已自动冷却，冷却结束后再继续".into()))
        }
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

/// 只在「在访达中显示」时用：路径必须在你的用户目录里、且确实存在
fn reveal(url: &url::Url) {
    let Some((_, p)) = url.query_pairs().find(|(k, _)| k == "path") else { return };
    let Ok(path) = fs::canonicalize(p.as_ref()) else { return };
    if path.starts_with(home()) {
        let _ = Command::new("/usr/bin/open").arg("-R").arg(path).status();
    }
}

fn open_external(url: &url::Url) {
    if matches!(url.scheme(), "http" | "https") {
        let _ = Command::new("/usr/bin/open").arg(url.as_str()).status();
    }
}

// 每个页面加载前注入：标记「在 Mac 应用里」，用系统红绿灯替换设计稿画的，并让工具栏空白处可以拖动窗口
const INIT_JS: &str = r#"
(function () {
  document.documentElement.classList.add("in-app");
  if (location.origin !== "http://127.0.0.1:8780") return;
  var css = ".in-app .lights{visibility:hidden}.in-app .tb{-webkit-user-select:none;user-select:none;cursor:default}";
  document.addEventListener("DOMContentLoaded", function () { var s = document.createElement("style"); s.textContent = css; document.head.append(s); });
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
    let app = tauri::Builder::default()
        .menu(|h| zh_menu(h))
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.show();
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Flow 工作台")
                .inner_size(1440.0, 900.0)
                .min_inner_size(980.0, 640.0)
                .title_bar_style(tauri::TitleBarStyle::Overlay)
                .hidden_title(true)
                .traffic_light_position(tauri::LogicalPosition::new(18.0, 25.0))
                .disable_drag_drop_handler() // 交给网页处理：从访达拖文件进首帧
                .initialization_script(INIT_JS)
                .on_navigation(|url| {
                    if url.scheme() == "flowstudio" {
                        if url.host_str() == Some("reveal") {
                            reveal(url);
                        }
                        return false;
                    }
                    let ok = url.scheme() == "tauri" || url.as_str().starts_with(ORIGIN) || url.scheme() == "about";
                    if !ok {
                        open_external(url);
                    }
                    ok
                })
                .build()?;

            let handle = app.handle().clone();
            app.manage(Backend(Mutex::new(None)));
            thread::spawn(move || {
                match start_backend() {
                    Ok(child) => {
                        *handle.state::<Backend>().0.lock().unwrap() = child;
                    }
                    Err(e) => {
                        let js = format!("showError({}, {})", serde_json::to_string("工作台后端没起来").unwrap(), serde_json::to_string(&e).unwrap());
                        let _ = window.eval(&js);
                        return;
                    }
                }
                // 等后端就绪（最多 60 秒）再把窗口切过去
                for _ in 0..240 {
                    if port_open() {
                        let url = url::Url::parse(&format!("{ORIGIN}/")).unwrap();
                        let _ = window.navigate(url);
                        let h2 = handle.clone();
                        thread::spawn(move || watch_events(h2));
                        return;
                    }
                    thread::sleep(Duration::from_millis(250));
                }
                let detail = format!("等了 60 秒还没响应。日志在\n{}", log_path().display());
                let js = format!("showError({}, {})", serde_json::to_string("工作台后端没响应").unwrap(), serde_json::to_string(&detail).unwrap());
                let _ = window.eval(&js);
            });
            Ok(())
        })
        .on_window_event(|window, event| match event {
            // 关窗口只是藏起来（像「邮件」那样），后台任务继续跑；⌘Q 才真正退出
            WindowEvent::CloseRequested { api, .. } => {
                api.prevent_close();
                let _ = window.hide();
            }
            WindowEvent::Focused(true) => set_badge(window.app_handle(), 0),
            _ => {}
        })
        .build(tauri::generate_context!())
        .expect("启动失败");

    app.run(|app, event| match event {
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
            if let Some(b) = app.try_state::<Backend>() {
                if let Some(mut child) = b.0.lock().unwrap().take() {
                    stop_backend(&mut child);
                }
            }
        }
        _ => {}
    });
}
